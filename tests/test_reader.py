# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""本地阅读流程。模拟 OCR 输出，不要求 CI 安装模型或访问网络。"""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import read_long_image as reader  # noqa: E402


def box(x, y, text, score="0.96"):
    return [[[x, y], [x + 35, y], [x + 35, y + 15], [x, y + 15]], text, score]


class ReaderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "待阅读 图片.png"
        Image.new("RGB", (240, 800), "white").save(self.src)

    def run_reader(self, mode, engine=None, error=None):
        out = self.root / mode
        stream = io.StringIO()
        with patch.object(reader, "_load_engine", return_value=engine, side_effect=error) as load:
            with redirect_stdout(stream), redirect_stderr(io.StringIO()):
                self.assertEqual(reader.main([str(self.src), "--mode", mode, "-o", str(out)]), 0)
        self.loaded = load.called
        return json.loads(stream.getvalue())

    def test_auto_text_keeps_positions_and_duplicate_words(self):
        def ocr(data):
            print("engine message")
            return [box(2, 425, "相同"), box(2, 16, "相同"), box(2, 100, "疑字", "0.55")], []

        result = self.run_reader("auto", ocr)
        self.assertEqual(result["mode"], "text")
        self.assertEqual(Path(result["draft"]).read_text(encoding="utf-8"), "相同\n疑字\n相同\n")
        lines = json.loads(Path(result["boxes"]).read_text(encoding="utf-8"))
        self.assertEqual([l["top"] for l in lines], [16, 100, 425])
        self.assertEqual(result["low_confidence_count"], 1)
        self.assertLessEqual(result["review"][0]["y_start"], 100)
        self.assertGreaterEqual(result["review"][0]["y_end"], 115)
        self.assertTrue(Path(result["review"][0]["path"]).exists())
        self.assertFalse((self.root / "auto" / "slices").exists())

    def test_auto_table_preserves_multiline_and_empty_cells(self):
        with Image.open(self.src) as image:
            draw = ImageDraw.Draw(image)
            for x in [12, 80, 150, 227]:
                draw.line((x, 100, x, 340), fill="black")
            for y in [100, 160, 250, 340]:
                draw.line((12, y, 227, y), fill="black")
            image.save(self.src)
        rows = [box(20, 18, "表前"), box(90, 116, "品名"), box(20, 118, "编号"),
                box(160, 116, "金额"), box(20, 192, "1"), box(90, 170, "红"),
                box(90, 204, "苹果"), box(160, 194, "12"), box(20, 264, "2"),
                box(160, 269, "18"), box(20, 388, "表后")]
        result = self.run_reader("auto", lambda data: (rows, []))
        self.assertEqual(result["mode"], "table")
        self.assertEqual(len(result["grids"]), 1)
        self.assertEqual(Path(result["draft"]).read_text(encoding="utf-8").splitlines(),
                         ["表前", "编号\t品名\t金额", "1\t红 苹果\t12", "2\t\t18", "表后"])
        self.assertEqual(len(result["review"]), 1)
        check = result["review"][0]
        self.assertLessEqual(check["y_start"], 100)
        self.assertGreaterEqual(check["y_end"], 340)

    def test_borderless_table_request_checks_all_rows(self):
        result = self.run_reader("table", lambda data: ([box(10, 70, "金额")], []))
        self.assertEqual(result["mode"], "table")
        self.assertEqual(result["grids"], [])
        self.assertEqual(result["review"][0]["y_start"], 0)
        self.assertEqual(result["review"][-1]["y_end"], 800)

    def test_high_score_amount_identifier_and_undetected_row_get_reviewed(self):
        with Image.new("RGB", (240, 800), "white") as image:
            draw = ImageDraw.Draw(image)
            draw.rectangle((10, 320, 90, 334), fill="black")
            image.save(self.src)
        rows = [box(10, 10, "标题"), box(10, 140, "¥225.30"),
                box(10, 500, "name_id"), box(10, 695, "git reset")]
        result = self.run_reader("text", lambda data: (rows, []))
        self.assertEqual(result["low_confidence_count"], 0)
        for y in (140, 320, 500, 695):
            self.assertTrue(any(item["y_start"] <= y < item["y_end"] for item in result["review"]), y)

    def test_long_review_keeps_overlapping_original_pixels(self):
        with Image.new("RGB", (120, 4300), "white") as image:
            draw = ImageDraw.Draw(image)
            draw.line((0, 0, 119, 4299), fill="black")
            checks = reader._review_images(image, self.root, [(0, image.height)])
            self.assertEqual(checks[0]["y_start"], 0)
            self.assertEqual(checks[-1]["y_end"], image.height)
            for a, b in zip(checks, checks[1:]):
                self.assertEqual(a["y_end"] - b["y_start"], 80)
            for item in checks:
                with Image.open(item["path"]) as crop:
                    expected = image.crop((0, item["y_start"], 120, item["y_end"]))
                    self.assertEqual(crop.tobytes(), expected.tobytes())

    def test_mixed_uses_original_splitter_without_ocr(self):
        self.src = ROOT / "examples" / "demo_long.png"
        result = self.run_reader("auto")
        self.assertFalse(self.loaded)
        self.assertEqual(result["mode"], "visual")
        self.assertGreater(result["slice_count"], 1)
        self.assertEqual(result["slices"][0]["y_start"], 0)
        self.assertEqual(result["slices"][-1]["y_end"], result["height"])
        self.assertTrue(all(Path(s["path"]).exists() for s in result["slices"]))

    def test_missing_broken_or_empty_ocr_use_visual(self):
        for mode, error in [("auto", ImportError()), ("table", RuntimeError()), ("text", None)]:
            with self.subTest(mode=mode):
                result = self.run_reader(mode, lambda data: (None, None), error)
                self.assertTrue(self.loaded)
                self.assertEqual(result["mode"], "visual")
                self.assertIn("reason", result)
                self.assertNotIn("draft", result)
                self.assertTrue(Path(result["slices"][0]["path"]).is_file())

    def test_hard_overlap_coords_and_conflicting_recognitions(self):
        im = Image.new("RGB", (240, 540), "white")
        it = iter([([box(20, 224, "错字")], []),
                   ([box(20, 24, "正文"), box(20, 92, "正文"), box(20, 221, "尾段")], []),
                   ([box(20, 21, "尾段"), box(20, 108, "末行")], [])])
        with patch.object(reader, "OCR_HEIGHT", 250):
            lines, suspects = reader._recognize(im, [], lambda data: next(it))
        self.assertEqual([(l.text, l.top) for l in lines],
                         [("正文", 224), ("正文", 292), ("尾段", 421), ("末行", 508)])
        self.assertEqual(suspects, [(224, 239)])

    def test_oriented_transparent_input(self):
        with Image.new("RGBA", (800, 240), (0, 0, 0, 0)) as image:
            exif = image.getexif()
            exif[274] = 6
            image.save(self.src, exif=exif)
        seen = []

        def engine(data):
            with Image.open(io.BytesIO(data)) as page:
                seen.append((page.size, page.getpixel((10, 10))))
            return [box(20, 40, "upright")], []

        self.run_reader("text", engine)
        self.assertEqual(seen, [((240, 800), (255, 255, 255))])

    def test_cli_from_another_directory_and_no_overwrite(self):
        out = self.root / "新建 目录"
        command = [sys.executable, reader.__file__, str(self.src), "--mode", "visual", "-o", str(out)]
        proc = subprocess.run(command, cwd=self.root, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["mode"], "visual")
        old = Path(report["slices"][0]["path"])
        before = old.read_bytes()
        proc = subprocess.run(command, cwd=self.root, capture_output=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(old.read_bytes(), before)

    def test_normal_visual_returns_source_without_copy(self):
        Image.new("RGB", (200, 250), "white").save(self.src)
        result = self.run_reader("visual")
        self.assertFalse(self.loaded)
        self.assertFalse(result["was_split"])
        self.assertEqual(Path(result["slices"][0]["path"]), self.src.resolve())


if __name__ == "__main__":
    unittest.main()

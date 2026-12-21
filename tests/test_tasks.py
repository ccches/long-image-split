# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""任务入口、混排、对话、表格、多页评分和输出完整性。"""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import long_image as cli
import read_long_image as rd
import smart_split_long_image as sp
from test_reader import box


class Tasks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.src = self.tmp / "长 图.png"
        Image.new("RGB", (400, 1080), "white").save(self.src)

    def run_task(self, task, output, *extra, engine=None):
        stream = io.StringIO()
        with patch.object(rd, "_load_engine", return_value=engine) as loader, redirect_stdout(stream):
            self.assertEqual(cli.main([str(self.src), "--task", task, "-o", str(self.tmp / output),
                                       *extra]), 0)
        self.loaded = loader.called
        return json.loads(stream.getvalue())

    def test_short_score_calibration(self):
        def engine(data):
            return [box(10, 100, "好", ".49"), box(10, 300, "张三", ".62"),
                    box(10, 500, "疑", ".3"), box(10, 700, "疑问", ".34"),
                    box(10, 800, "测试甲", ".73"), box(10, 900, "测试乙", ".74")], []
        engine.ocr_version = "1.2.3"
        result = self.run_task("auto", "old", engine=engine)
        saved = json.loads(Path(result["boxes"]).read_text(encoding="utf-8"))
        self.assertEqual((saved[0]["score"], saved[0]["calibrated_score"]), (.49, .98))
        self.assertEqual(result["low_confidence_count"], 2)
        self.assertEqual(result["review"][0]["y_start"], 464)
        engine.ocr_version = "other"
        other = self.run_task("auto", "new", engine=engine)
        self.assertEqual(other["score_calibration"], "none")
        self.assertEqual(other["line_count"], 4)
        self.assertEqual(other["review_fraction"], 1)

    def test_mix_mask_and_strict_original(self):
        with Image.new("RGB", (400, 1080), "white") as image:
            draw = ImageDraw.Draw(image)
            for start, end in [(15, 30), (110, 890), (978, 995)]:
                draw.rectangle((36, start, 353, end), fill="black")
            image.save(self.src)
        seen = []
        def engine(data):
            with Image.open(io.BytesIO(data)) as part:
                seen.append(part.getpixel((110, 300)))
            return [box(36, 15, "上文"), box(36, 978, "下文")], []
        mixed = self.run_task("summarize", "hybrid", engine=engine)
        self.assertEqual(mixed["mode"], "hybrid")
        self.assertEqual(mixed["review_level"], "fast")
        self.assertEqual(mixed["visual_regions"], [{"y_start": 110, "y_end": 891}])
        self.assertGreater(mixed["review_fraction"], .7)
        self.assertLess(mixed["review_fraction"], 1)
        with Image.open(mixed["review"][0]["path"]) as check:
            self.assertEqual(check.getpixel((110, 300)), (0, 0, 0))
        strict = self.run_task("transcribe", "strict", engine=engine)
        self.assertEqual(seen, [(255, 255, 255), (0, 0, 0)])
        self.assertEqual(strict["review_fraction"], 1)
        self.assertEqual(strict["visual_regions"], [])
        self.assertEqual(json.loads(Path(strict["index"]).read_text(encoding="utf-8")), strict)

    def test_fast_keeps_key_information(self):
        def engine(data):
            return [box(10, 100, "普通", ".74"), box(10, 400, "¥600"),
                    box(10, 880, "其它")], []
        fast = self.run_task("auto", "fast", "--review-level", "fast", engine=engine)
        standard = self.run_task("auto", "standard", engine=engine)
        self.assertEqual(len(fast["review"]), 1)
        self.assertLess(fast["review"][0]["y_start"], 400)
        self.assertEqual(len(standard["review"]), 2)
        priority = json.loads(Path(fast["checks"]).read_text(encoding="utf-8"))
        self.assertEqual([item["box"] for item in priority if item["critical"]], [2])

    def test_brief_index_and_option_order(self):
        stream = io.StringIO()
        with redirect_stdout(stream):
            rc = cli.main(["--task", "visual", "--brief", "--max-pixels", "500000",
                           str(self.src), "-o", str(self.tmp / "brief")])
        self.assertEqual(rc, 0)
        report = json.loads(stream.getvalue())
        self.assertNotIn("slices", report)
        full = json.loads(Path(report["index"]).read_text(encoding="utf-8"))
        self.assertEqual(len(full["slices"]), report["slice_count"])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--task", "split", "--ratio", "1.2", str(self.src),
                                       "-o", str(self.tmp / "ordered")]), 0)

    def test_chat_time_side_and_duplicates(self):
        rows = [box(180, 60, "昨天 12:30"), box(40, 100, "好的"), box(320, 170, "好的"),
                box(179, 260, "撤回了一条消息"), box(105, 330, "谢谢")]
        result = self.run_task("chat", "dialog", engine=lambda d: (rows, []))
        items = json.loads(Path(result["messages"]).read_text(encoding="utf-8"))
        self.assertEqual([m.get("side") for m in items], [None, "左", "右", "待核", "左"])
        self.assertEqual(items[2]["time"], "昨天 12:30")
        self.assertEqual(items[1]["text"], items[2]["text"])
        self.assertEqual(result["review_fraction"], 1)

    def test_borderless_table_misalignment_and_empty_cell(self):
        rows = [box(40, 13, "标题")]
        for index, values in enumerate([["姓名", "地区", "收入"], ["小红", "", "25"],
                                       ["李四", "北京", "62"], ["王五", "上海", "50"]]):
            rows.extend(box(x, 110 + 43 * index - j, text)
                        for j, (text, x) in enumerate(zip(values, (10, 136, 300))) if text)
        result = self.run_task("table", "tab", engine=lambda d: (rows, []))
        self.assertEqual(result["grids"][0]["kind"], "inferred")
        self.assertEqual(Path(result["draft"]).read_text(encoding="utf-8").splitlines(),
                         ["标题", "姓名\t地区\t收入", "小红\t\t25", "李四\t北京\t62", "王五\t上海\t50"])

    def test_reading_order_and_soft_wrap(self):
        rows = [rd.Line("左侧", .9, 12, 12, 66, 38), rd.Line("右侧", .9, 140, 10, 220, 36),
                rd.Line("未结束的", .9, 12, 100, 384, 124), rd.Line("句子", .9, 10, 132, 60, 156)]
        self.assertEqual(rd._draft(rows, [], 400, True), "左侧 右侧\n未结束的句子\n")
        self.assertIn("的\n句", rd._draft(rows, [], 400, False))

    def test_pdf_and_visual_no_ocr(self):
        self.src = ROOT / "examples/lakeside.png"
        with patch.object(sp, "PDF_BATCH_PIXELS", 1):
            report = self.run_task("pdf", "文件.pdf")
        self.assertFalse(self.loaded)
        self.assertEqual(report["page_count"], 3)
        self.assertTrue(Path(report["pdf"]).read_bytes().startswith(b"%PDF"))
        self.assertNotIn("path", report["slices"][0])
        visual = self.run_task("visual", "overview")
        self.assertFalse(self.loaded)
        with Image.open(visual["overview"]) as overview:
            self.assertLessEqual(overview.height, 1600)
        self.assertEqual(visual["slice_count"], 3)

    def test_smart_protect_boxes_and_match_plan(self):
        self.src = ROOT / "examples/lakeside.png"
        result = self.run_task("split", "split")
        self.assertFalse(self.loaded)
        self.assertEqual([s["y_end"] for s in result["slices"]], [765, 1564, 2370])
        boxes = [{"top": 705, "bottom": 830}]
        plan = sp.build_cut_plan(str(self.src), cut_policy="smart", boxes=boxes)
        self.assertNotEqual(plan["windows"][0]["suggested_y"], 765)
        info = sp.smart_split_with_info(str(self.src), self.tmp / "smart", cut_policy="smart",
                                        boxes=boxes, quiet=True)
        self.assertEqual([s.y_end for s in info.slices[:-1]],
                         [w["suggested_y"] or w["auto_cut_y"] for w in plan["windows"]])
        with self.assertRaises(ValueError):
            sp.smart_split_with_info(str(self.src), self.tmp / "invalid", cut_policy="smart",
                                     boxes=boxes, explicit_cuts=[765], quiet=True)

    def test_smart_looks_ahead(self):
        # 局部最宽切口 149 会导致下一页硬切，另一条路有两个连续的自然切口。
        bands = [sp.BlankBand(131, 136, 6, 134), sp.BlankBand(143, 154, 12, 149),
                 sp.BlankBand(225, 230, 6, 228)]
        path = sp._plan_slices(bands, 375, 150, 0, "smart")
        self.assertEqual([s[2] for s in path], ["blank", "blank", "eof"])
        self.assertEqual(path[0][1], 134)

    def test_smart_hard_overlap_and_text_boundary(self):
        with Image.new("RGB", (400, 1400), "white") as image:
            features = sp._cut_features(image, [], 600, [{"top": 574, "bottom": 615}])
        path = sp._plan_slices([], 1400, 600, 0, "smart", features=features)
        self.assertEqual(path[0][1], 574)
        self.assertEqual(path[1][0], 494)
        self.assertEqual(path[-1][1], 1400)
        for prev, nxt in zip(path, path[1:]):
            self.assertEqual(prev[1] - nxt[0], nxt[3])
            self.assertGreater(nxt[0], prev[0])

    def test_oversized_grid_avoids_ink(self):
        with Image.new("RGB", (400, 1380), "white") as image:
            draw = ImageDraw.Draw(image)
            for x in (20, 150, 260, 380):
                draw.line((x, 0, x, 1379), fill="black")
            for y in range(0, 1380, 80):
                draw.line((20, y, 380, y), fill="black")
                draw.rectangle((41, y + 18, 121, y + 62), fill="black")
            image.save(self.src)
        result = self.run_task("split", "long-table")
        self.assertGreater(result["hard_cut_count"], 0)
        for part in result["slices"][:-1]:
            self.assertFalse(18 <= part["y_end"] % 80 <= 62)
        self.assertEqual(result["slices"][1]["overlap_top"], 80)

    def test_strip_boundary_and_fallback(self):
        with Image.new("RGB", (800, 3700), "white") as image:
            draw = ImageDraw.Draw(image)
            draw.rectangle((80, 260, 240, 2460), fill="black")
            draw.rectangle((120, 2820, 240, 3200), fill="black")
            buf, w = sp._prepare_gray(image, .03)
            self.assertEqual(sp._scan_bands(image, .03, 12, 6),
                             sp._collect_blank_bands(buf, w, image.height, 12, 6))
        with patch.object(rd, "OCR_MAX_PIXELS", 100):
            result = self.run_task("chat", "fallback")
            self.assertFalse(self.loaded)
            self.assertEqual(result["mode"], "visual")
            self.assertIn("预算", result["reason"])

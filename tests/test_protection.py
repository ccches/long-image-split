# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""文件输出、切缝坐标和像素预算回归。"""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import smart_split_long_image as sp


class ProtectionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.src = self.tmp / "input.png"
        self.src.write_bytes((ROOT / "examples/lakeside.png").read_bytes())
        self.out = self.tmp / "pages"

    def run_cli(self, *options):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return sp.main([str(self.src), "-o", str(self.out)] + list(map(str, options)))

    def test_source_even_if_clean(self):
        self.out.mkdir()
        for name, options in [("slice_01.png", []), ("slice_99.png", ["--clean"]),
                              ("slice_02.png", ["--clean", "--overwrite"])]:
            self.src = self.out / name
            contents = (ROOT / "examples/lakeside.png").read_bytes()
            self.src.write_bytes(contents)
            self.assertEqual(self.run_cli(*options), 1)
            self.assertEqual(self.src.read_bytes(), contents)
            self.src.unlink()

    def test_no_partial_writes(self):
        self.out.mkdir()
        second = self.out / "slice_02.png"
        second.write_bytes(b"keep")
        stale = self.out / "slice_99.jpg"
        stale.write_bytes(b"keep")
        self.assertEqual(self.run_cli("--clean"), 1)
        self.assertEqual(second.read_bytes(), b"keep")
        self.assertTrue(stale.exists())
        self.assertFalse((self.out / "slice_01.png").exists())
        self.assertEqual(self.run_cli("--overwrite", "--clean"), 0)
        self.assertFalse(stale.exists())
        with Image.open(second) as part:
            self.assertEqual(part.width, 720)

    def test_external_outputs_and_aliases(self):
        before = self.src.read_bytes()
        for opts in [("--plan", self.src), ("--pdf", self.src),
                     ("--seam-preview", self.src), ("--pdf", self.out / "slice_01.png"),
                     ("--pdf", self.tmp / "a.pdf", "--seam-preview", self.tmp / "a.pdf")]:
            self.assertEqual(self.run_cli(*opts, "--overwrite"), 1)
            self.assertFalse(self.out.exists())
            self.assertEqual(self.src.read_bytes(), before)
        try:
            os.link(self.src, self.tmp / "alias.pdf")
        except OSError:
            self.skipTest("filesystem without hard links")
        self.assertEqual(self.run_cli("--overwrite", "--pdf", self.tmp / "alias.pdf"), 1)
        self.assertEqual(self.src.read_bytes(), before)

    def test_sheet_collision(self):
        sheet = self.tmp / "plan_w2.png"
        sheet.write_bytes(b"keep")
        self.assertEqual(self.run_cli("--plan", self.tmp / "plan.json", "--cut-policy", "widest"), 1)
        self.assertFalse((self.tmp / "plan_w1.png").exists())
        self.assertEqual(sheet.read_bytes(), b"keep")

    def test_budget_and_ignored_cuts(self):
        self.assertEqual(self.run_cli("--max-pixels", 1000000), 1)
        self.assertEqual(self.run_cli("--aspect-limit", 4, "--cuts", "[765]"), 1)
        self.assertEqual(self.run_cli("--aspect-limit", 4, "--pdf", self.tmp / "book.pdf",
                                      "--seam-preview", self.tmp / "missing.png"), 1)
        self.assertFalse((self.tmp / "book.pdf").exists())

    def test_preview_coordinates(self):
        preview = self.tmp / "seams.png"
        self.assertEqual(self.run_cli("--min-blank", 9999, "--seam-preview", preview), 0)
        with Image.open(preview) as sheet:
            y = sp.SHEET_GAP + sp.SHEET_LABEL_HEIGHT + sp.SEAM_PREVIEW_SPAN
            self.assertEqual(sheet.getpixel((0, y)), (0, 90, 220))
            self.assertEqual(sheet.getpixel((0, y + 80)), (220, 0, 0))

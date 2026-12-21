# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""按需运行真实 OCR，默认测试无需安装模型。"""
import os
import unittest

import benchmark_ocr as bench


@unittest.skipUnless(os.environ.get("LONG_IMAGE_TEST_OCR") == "1", "set LONG_IMAGE_TEST_OCR=1")
class RealOCR(unittest.TestCase):
    def test_lakeside_mixed_text_and_table(self):
        result = bench.evaluate("lakeside", bench.ROOT / "examples/lakeside.png", "auto", bench.TRIP)
        self.assertEqual(result["mode"], "hybrid")
        self.assertEqual(result["actual_cells"], 15)
        self.assertGreaterEqual(result["matched_cells"], 14)
        self.assertLessEqual(result["missing_chars"] + result["extra_chars"], 8)
        self.assertEqual(result["duplicate_rows"], 0)
        self.assertEqual(result["order_mismatch_rows"], 0)
        if result["version"] == "1.2.3":
            self.assertLess(result["review_fraction"], .65)

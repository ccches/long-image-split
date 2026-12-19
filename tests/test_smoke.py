# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""冒烟测试：只用标准库 unittest + Pillow，随机/合成图，不依赖网络或任何本机路径。"""
import os
import re
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "smart_split_long_image.py")
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from smart_split_long_image import smart_split_long_image, slices_to_pdf  # noqa: E402

WHITE = (255, 255, 255)


def make_tall_image(path, w=120, content_blocks=8, block_h=100, gap_h=60):
    """造一张“内容块 + 纯白间隔”的竖长图；每一行都带可定位的颜色编码。"""
    blocks = []
    y = 0
    for _ in range(content_blocks):
        blocks.append((y, y + block_h))
        y += block_h + gap_h
    h = y
    im = Image.new("RGB", (w, h), WHITE)
    px = im.load()
    for top, bottom in blocks:
        for yy in range(top, bottom):
            for xx in range(w):
                px[xx, yy] = ((yy // 5) % 256, (yy * 3) % 256, (xx * 2) % 256)
    # 去掉最后一截多余的白边，让图尾落在内容上
    im = im.crop((0, 0, w, blocks[-1][1]))
    im.save(path)
    return im.size


def row_keys(img):
    """把每一行压成一个 bytes key，用于核对“原始行是否全部有序出现在切片里”。"""
    w, h = img.size
    data = img.tobytes()
    return [data[i * w * 3 : (i + 1) * w * 3] for i in range(h)]


class SmartSplitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_normal_aspect_not_split(self):
        p = os.path.join(self.dir, "square.png")
        Image.new("RGB", (200, 200), WHITE).save(p)
        out_dir = os.path.join(self.dir, "out")
        self.assertEqual(smart_split_long_image(p, out_dir=out_dir, quiet=True), [p])
        self.assertFalse(os.path.exists(out_dir), "无需切分时不应创建输出目录")

    def test_blank_row_preferred_and_lossless(self):
        src = os.path.join(self.dir, "tall.png")
        make_tall_image(src)
        out_dir = os.path.join(self.dir, "slices")
        paths = smart_split_long_image(src, out_dir=out_dir, quiet=True)
        self.assertGreater(len(paths), 1)
        for p in paths:
            self.assertTrue(os.path.exists(p))
            self.assertTrue(p.endswith("slice_01.png") or os.path.basename(p).startswith("slice_"))

        orig = Image.open(src).convert("RGB")
        orig_keys = row_keys(orig)
        # 顺序两指针：原始每一行必须按序出现在切片序列里（允许重叠，不允许丢失/乱序）
        pos = 0
        stitched_len = 0
        for p in paths:
            sl = Image.open(p).convert("RGB")
            self.assertEqual(sl.width, orig.width)
            stitched_len += sl.height
            for k in row_keys(sl):
                if pos < len(orig_keys) and k == orig_keys[pos]:
                    pos += 1
                else:
                    self.fail(f"切片行与原始图第 {pos} 行不连续，可能丢行或错位")
        self.assertEqual(pos, len(orig_keys), "原始图有行没有被任何切片覆盖")
        # 内容块之间有空白行，切点应全部落在空白行上 → 没有重叠
        self.assertEqual(stitched_len, orig.height, "空白行切分时不应产生重叠或截断")

    def test_hard_cut_keeps_overlap(self):
        # 整张图没有任何空白行（模拟长表格内部）：只能硬切，靠重叠防丢字
        w, h = 100, 900
        im = Image.new("RGB", (w, h))
        px = im.load()
        for yy in range(h):
            for xx in range(w):
                px[xx, yy] = ((yy * 7) % 256, (xx * 5) % 256, (yy * 3) % 256)
        src = os.path.join(self.dir, "dense.png")
        im.save(src)
        out_dir = os.path.join(self.dir, "dense_slices")
        paths = smart_split_long_image(src, out_dir=out_dir, quiet=True)
        self.assertGreater(len(paths), 1)
        first = Image.open(paths[0]).convert("RGB")
        second = Image.open(paths[1]).convert("RGB")
        # 默认 ratio=1.5、宽=100 → 目标片高 150，重叠 min(80, 150//5)=30
        self.assertEqual(first.height, 150)
        self.assertEqual(second.height, 150)
        self.assertEqual(
            first.crop((0, first.height - 30, w, first.height)).tobytes(),
            second.crop((0, 0, w, 30)).tobytes(),
            "硬切时相邻两片必须保留 30 像素重叠",
        )
        # 仍然不丢行
        orig_keys = row_keys(im)
        pos = 0
        for p in paths:
            sl = Image.open(p).convert("RGB")
            for k in row_keys(sl):
                if pos < len(orig_keys) and k == orig_keys[pos]:
                    pos += 1
        self.assertEqual(pos, len(orig_keys))

    def test_slices_to_pdf_and_cli(self):
        src = os.path.join(self.dir, "tall.png")
        make_tall_image(src)
        out_dir = os.path.join(self.dir, "cli_slices")
        pdf = os.path.join(self.dir, "out.pdf")
        proc = subprocess.run(
            [sys.executable, SCRIPT, src, "-o", out_dir, "--pdf", pdf, "-q"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.exists(pdf))
        with open(pdf, "rb") as fh:
            data = fh.read()
        self.assertTrue(data.startswith(b"%PDF"))
        pages = len(re.findall(rb"/Type\s*/Page\b", data))
        self.assertGreater(pages, 1)
        self.assertEqual(pages, len(os.listdir(out_dir)))

    def test_invalid_params(self):
        src = os.path.join(self.dir, "x.png")
        Image.new("RGB", (100, 1000), WHITE).save(src)
        with self.assertRaises(ValueError):
            smart_split_long_image(src, out_dir=os.path.join(self.dir, "x"), ratio=0, quiet=True)
        with self.assertRaises(ValueError):
            smart_split_long_image(src, out_dir=os.path.join(self.dir, "x"), fmt="bmp", quiet=True)


if __name__ == "__main__":
    unittest.main()

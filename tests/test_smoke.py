# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""测试套件：只用标准库 unittest + Pillow，随机/合成图，不依赖网络或任何本机路径。"""
import json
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

from smart_split_long_image import (  # noqa: E402
    slices_to_pdf,
    smart_split_long_image,
    smart_split_with_info,
)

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


def make_banded_image(path, w=120, h=600):
    """造一张 600 高的图：y=100..145 为 46px 宽空白带，y=166..173 为 8px 窄空白带，其余为内容。"""
    im = Image.new("RGB", (w, h), WHITE)
    px = im.load()
    for yy in range(h):
        if 100 <= yy < 146 or 166 <= yy < 174:
            continue
        for xx in range(w):
            px[xx, yy] = ((yy * 5) % 256, (xx * 3) % 256, 90)
    im.save(path)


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
        result = smart_split_with_info(src, out_dir=out_dir, quiet=True)
        paths = result.paths
        self.assertTrue(result.was_split)
        self.assertGreater(len(paths), 1)
        for p in paths:
            self.assertTrue(os.path.exists(p))
            self.assertTrue(os.path.basename(p).startswith("slice_"))

        # 第一段空白带在 [100, 160)，中点应落在空白带内部而非紧贴边缘
        first_cut = result.slices[0].y_end
        self.assertGreaterEqual(first_cut, 120)
        self.assertLessEqual(first_cut, 140)
        self.assertEqual(result.slices[0].cut_type, "blank")

        with Image.open(src) as raw_orig:
            orig = raw_orig.convert("RGB")
        orig_keys = row_keys(orig)
        # 顺序两指针：原始每一行必须按序出现在切片序列里（允许重叠，不允许丢失/乱序）
        pos = 0
        stitched_len = 0
        for p in paths:
            with Image.open(p) as raw_sl:
                sl = raw_sl.convert("RGB")
            self.assertEqual(sl.width, orig.width)
            stitched_len += sl.height
            for k in row_keys(sl):
                if pos < len(orig_keys) and k == orig_keys[pos]:
                    pos += 1
                else:
                    self.fail(f"切片行与原始图第 {pos} 行不连续，可能丢行或错位")
        self.assertEqual(pos, len(orig_keys), "原始图有行没有被任何切片覆盖")
        # 内容块之间有空白带，切点应全部落在空白带上 → 没有重叠
        self.assertEqual(stitched_len, orig.height, "空白带切分时不应产生重叠或截断")

    def test_single_row_gap_ignored_and_band_midpoint_chosen(self):
        # 构造一张图：y=120..139 为 20px 空白带；y=170 为仅 1px 宽的假空白（模拟字符内部缝隙）
        w, h = 120, 600
        im = Image.new("RGB", (w, h), WHITE)
        px = im.load()
        for yy in range(h):
            if 120 <= yy < 140 or yy == 170:
                continue
            for xx in range(w):
                px[xx, yy] = ((yy * 5) % 256, (xx * 3) % 256, 80)
        src = os.path.join(self.dir, "single_gap.png")
        im.save(src)
        out_dir = os.path.join(self.dir, "single_gap_slices")
        res = smart_split_with_info(src, out_dir=out_dir, ratio=1.5, min_blank_height=6, quiet=True)
        # target_h=180，应跳过 y=170 的 1px 缝隙，落在 [120, 140) 的中点 y=130
        self.assertEqual(res.slices[0].cut_type, "blank")
        self.assertEqual(res.slices[0].y_end, 130)

    def test_margin_ignores_scrollbar_and_border(self):
        # 构造带 3px 灰色右侧滚动条和 2px 左侧边框的长图
        src = os.path.join(self.dir, "scrollbar.png")
        w, h = 200, 1200
        im = Image.new("RGB", (w, h), WHITE)
        px = im.load()
        for block_idx in range(6):
            top = block_idx * 200
            for yy in range(top, top + 140):
                for xx in range(20, w - 20):
                    px[xx, yy] = (30, 30, (xx + yy) % 200)
        # 贯穿全高的左侧边框与右侧滚动条
        for yy in range(h):
            for xx in (0, 1, w - 3, w - 2, w - 1):
                px[xx, yy] = (120, 120, 120)
        im.save(src)

        out_dir = os.path.join(self.dir, "scrollbar_slices")
        res = smart_split_with_info(src, out_dir=out_dir, quiet=True)
        # 默认 margin_ratio=0.03（200*0.03=6px）会忽略边框和滚动条，因此全部走空白带切分
        self.assertTrue(res.was_split)
        self.assertEqual(sum(1 for s in res.slices if s.cut_type == "hard"), 0)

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
        res = smart_split_with_info(src, out_dir=out_dir, quiet=True)
        paths = res.paths
        self.assertGreater(len(paths), 1)
        self.assertEqual(res.slices[0].cut_type, "hard")
        self.assertEqual(res.slices[1].overlap_top, 30)

        with Image.open(paths[0]) as r0, Image.open(paths[1]) as r1:
            first = r0.convert("RGB")
            second = r1.convert("RGB")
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
            with Image.open(p) as rsl:
                sl = rsl.convert("RGB")
            for k in row_keys(sl):
                if pos < len(orig_keys) and k == orig_keys[pos]:
                    pos += 1
        self.assertEqual(pos, len(orig_keys))

    def test_tail_merge_prevents_tiny_sliver(self):
        # 宽 100、ratio=1.5 -> target_h=150，硬切重叠 30，两片正常覆盖 120+150=270。
        # 总高 295 时，若不合并尾片会多出仅 25px 新内容的第 3 片；默认 tail_merge_ratio=0.2 应合并成 2 片。
        w, h = 100, 295
        im = Image.new("RGB", (w, h))
        px = im.load()
        for yy in range(h):
            for xx in range(w):
                px[xx, yy] = ((yy * 7) % 256, (xx * 5) % 256, (yy * 3) % 256)
        src = os.path.join(self.dir, "tail.png")
        im.save(src)

        merged_dir = os.path.join(self.dir, "merged")
        res_merged = smart_split_with_info(src, out_dir=merged_dir, quiet=True)
        self.assertEqual(len(res_merged.slices), 2)
        self.assertGreaterEqual(res_merged.slices[-1].height, 150)

        unmerged_dir = os.path.join(self.dir, "unmerged")
        res_unmerged = smart_split_with_info(src, out_dir=unmerged_dir, tail_merge_ratio=0, quiet=True)
        self.assertEqual(len(res_unmerged.slices), 3)

    def test_rgba_transparency_flattened_to_white(self):
        # 透明像素底层 RGB 为黑色 (0,0,0,0)，验证空白带判定和 JPG/PDF 导出都会铺白底
        w, h = 120, 600
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        px = im.load()
        for block_idx in range(4):
            top = block_idx * 150
            for yy in range(top, top + 90):
                for xx in range(10, w - 10):
                    px[xx, yy] = (20, 40, (xx * 2) % 256, 255)
        src = os.path.join(self.dir, "alpha.png")
        im.save(src)

        out_dir = os.path.join(self.dir, "alpha_jpg")
        res = smart_split_with_info(src, out_dir=out_dir, fmt="jpg", quiet=True)
        self.assertTrue(res.was_split)
        self.assertEqual(sum(1 for s in res.slices if s.cut_type == "hard"), 0)
        # 检查透明角落像素是否铺成白底（接近 255 而非 0）
        with Image.open(res.paths[0]) as sl:
            corner = sl.getpixel((0, 0))
            self.assertGreater(min(corner), 240, f"透明底转 JPG 应为白底而非黑底，实际为 {corner}")

        pdf = os.path.join(self.dir, "alpha.pdf")
        slices_to_pdf(res.paths, pdf)
        self.assertTrue(os.path.exists(pdf))

    def test_exif_orientation_transposed(self):
        # 原始像素存储为横图 600x100，EXIF Orientation=6（顺时针 90°）后应为竖图 100x600
        im = Image.new("RGB", (600, 100), WHITE)
        px = im.load()
        for xx in range(600):
            if (xx // 120) % 2 == 0:
                for yy in range(100):
                    px[xx, yy] = (40, (yy * 2) % 256, (xx * 3) % 256)
        exif = im.getexif()
        exif[0x0112] = 6  # Orientation = Rotate 90 CW
        src = os.path.join(self.dir, "rotated.jpg")
        im.save(src, format="JPEG", exif=exif.tobytes())

        out_dir = os.path.join(self.dir, "exif_slices")
        res = smart_split_with_info(src, out_dir=out_dir, quiet=True)
        self.assertTrue(res.was_split, "带 EXIF 竖向标记的图片应被识别为竖长图并切分")
        self.assertEqual(res.width, 100)
        self.assertEqual(res.height, 600)
        self.assertTrue(all(p.endswith(".jpg") for p in res.paths), "jpg 源应默认输出 jpg")

    def test_aspect_limit_and_force_cli(self):
        src = os.path.join(self.dir, "medium.png")
        Image.new("RGB", (200, 400), WHITE).save(src)  # aspect = 2.0 <= 2.2
        out_default = os.path.join(self.dir, "default_out")
        self.assertEqual(smart_split_long_image(src, out_dir=out_default, quiet=True), [src])
        self.assertFalse(os.path.exists(out_default))

        out_force = os.path.join(self.dir, "force_out")
        proc = subprocess.run(
            [sys.executable, SCRIPT, src, "-o", out_force, "--force", "--json"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["was_split"])
        self.assertGreater(payload["slice_count"], 1)

    def test_clean_removes_stale_slices(self):
        src = os.path.join(self.dir, "tall.png")
        make_tall_image(src, content_blocks=4)
        out_dir = os.path.join(self.dir, "reuse_dir")
        os.makedirs(out_dir, exist_ok=True)
        stale = os.path.join(out_dir, "slice_99.png")
        keep = os.path.join(out_dir, "notes.txt")
        Image.new("RGB", (10, 10), WHITE).save(stale)
        with open(keep, "w", encoding="utf-8") as fh:
            fh.write("keep")

        smart_split_long_image(src, out_dir=out_dir, clean=True, quiet=True)
        self.assertFalse(os.path.exists(stale), "--clean 应清理旧切片文件")
        self.assertTrue(os.path.exists(keep), "--clean 不应删除无关文件")

    def test_tiny_width_no_infinite_loop(self):
        # w=1, ratio=0.5 -> int(w*ratio)=0，必须保护不陷入死循环
        src = os.path.join(self.dir, "tiny.png")
        Image.new("RGB", (1, 10), (10, 20, 30)).save(src)
        out_dir = os.path.join(self.dir, "tiny_out")
        paths = smart_split_long_image(src, out_dir=out_dir, ratio=0.5, quiet=True)
        self.assertGreater(len(paths), 1)

    def test_over_100_slices_zero_padded(self):
        # 20x2500、ratio=1.0 -> target_h=20，超过 100 片，应自动 3 位补零保证字典序正确
        src = os.path.join(self.dir, "ultra_tall.png")
        Image.new("RGB", (20, 2500), (10, 20, 30)).save(src)
        out_dir = os.path.join(self.dir, "many_slices")
        paths = smart_split_long_image(src, out_dir=out_dir, ratio=1.0, tail_merge_ratio=0, quiet=True)
        self.assertGreaterEqual(len(paths), 100)
        names = [os.path.basename(p) for p in paths]
        self.assertTrue(names[0].startswith("slice_001."))
        self.assertEqual(names, sorted(names), "超过 99 片时文件名必须按字典序严格有序")

    def test_slices_to_pdf_and_cli_json(self):
        src = os.path.join(self.dir, "tall.png")
        make_tall_image(src)
        out_dir = os.path.join(self.dir, "cli_slices")
        pdf = os.path.join(self.dir, "out.pdf")
        proc = subprocess.run(
            [sys.executable, SCRIPT, src, "-o", out_dir, "--pdf", pdf, "--json"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["was_split"])
        self.assertEqual(payload["pdf"], pdf)
        self.assertEqual(payload["slice_count"], len(payload["slices"]))
        self.assertTrue(os.path.exists(pdf))
        with open(pdf, "rb") as fh:
            data = fh.read()
        self.assertTrue(data.startswith(b"%PDF"))
        pages = len(re.findall(rb"/Type\s*/Page\b", data))
        self.assertGreater(pages, 1)
        self.assertEqual(pages, len(os.listdir(out_dir)))

    def test_decompression_bomb_handled_in_cli(self):
        src = os.path.join(self.dir, "bomb_test.png")
        Image.new("RGB", (100, 500), WHITE).save(src)  # 50,000 pixels
        proc = subprocess.run(
            [sys.executable, SCRIPT, src, "-o", os.path.join(self.dir, "bomb_out"), "--max-pixels", "100"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--max-pixels 0", proc.stderr)

    def test_invalid_params(self):
        src = os.path.join(self.dir, "x.png")
        Image.new("RGB", (100, 1000), WHITE).save(src)
        with self.assertRaises(ValueError):
            smart_split_long_image(src, out_dir=os.path.join(self.dir, "x"), ratio=0, quiet=True)
        with self.assertRaises(ValueError):
            smart_split_long_image(src, out_dir=os.path.join(self.dir, "x"), fmt="bmp", quiet=True)
        with self.assertRaises(ValueError):
            smart_split_long_image(src, out_dir=os.path.join(self.dir, "x"), min_blank_height=0, quiet=True)
        with self.assertRaises(ValueError):
            smart_split_long_image(src, out_dir=os.path.join(self.dir, "x"), margin_ratio=0.5, quiet=True)
        with self.assertRaises(ValueError):
            smart_split_long_image(src, out_dir=os.path.join(self.dir, "x"), quality=0, quiet=True)
        with self.assertRaises(ValueError):
            slices_to_pdf([src], os.path.join(self.dir, "bad.pdf"), page_width_pt=0)


    def test_cut_policy_default_widest_mid(self):
        src = os.path.join(self.dir, "banded.png")
        make_banded_image(src)

        def first_cut(policy):
            res = smart_split_with_info(
                src,
                out_dir=os.path.join(self.dir, f"policy_{policy}"),
                cut_policy=policy,
                quiet=True,
            )
            self.assertTrue(res.was_split)
            self.assertEqual(res.cut_policy, policy)
            self.assertEqual(res.slices[0].cut_type, "blank")
            return res.slices[0].y_end

        # 窗口 108..180 内有 46px 宽空白带（中点 123）与 8px 窄空白带（中点 170）
        self.assertEqual(first_cut("default"), 170, "default 应保持旧行为：取最靠下的空白带")
        self.assertEqual(first_cut("widest"), 123, "widest 应取最宽的空白带")
        self.assertEqual(first_cut("mid"), 170, "mid 应取中点最接近目标片高 180 的空白带")
        with self.assertRaises(ValueError):
            smart_split_with_info(
                src,
                out_dir=os.path.join(self.dir, "policy_bad"),
                cut_policy="unknown",
                quiet=True,
            )

    def test_plan_cli_lists_candidates_and_contact_sheet(self):
        src = os.path.join(self.dir, "banded.png")
        make_banded_image(src)
        plan_path = os.path.join(self.dir, "plan", "plan.json")
        proc = subprocess.run(
            [sys.executable, SCRIPT, src, "--plan", plan_path, "--cut-policy", "widest"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.exists(plan_path))
        with open(plan_path, "r", encoding="utf-8") as fh:
            plan_obj = json.load(fh)
        self.assertTrue(plan_obj["was_split"])
        self.assertEqual(plan_obj["cut_policy"], "widest")
        self.assertGreaterEqual(plan_obj["seam_count"], 1)
        first = plan_obj["windows"][0]
        self.assertEqual(first["seam"], 1)
        ys = sorted(c["y"] for c in first["candidates"])
        self.assertIn(123, ys)
        self.assertIn(170, ys)
        for cand in first["candidates"]:
            self.assertEqual(cand["height"], cand["y_bottom"] - cand["y_top"] + 1)
            self.assertTrue(cand["y_top"] <= cand["y"] <= cand["y_bottom"])
        self.assertEqual(first["suggested_y"], 123, "widest 应推荐 46px 宽空白带中点 123")
        sheet = first.get("contact_sheet")
        self.assertTrue(sheet and os.path.exists(sheet))
        with Image.open(sheet) as sh:
            self.assertEqual(sh.width, 120 * 2 + 12 * 3, "两个候选应按双列接触表排列")
            self.assertEqual(sh.height, 12 + 1 * (34 + 140 + 12))

    def test_cuts_cli_y_list_plan_selections_and_reject_content_row(self):
        src = os.path.join(self.dir, "banded.png")
        make_banded_image(src)
        plan_path = os.path.join(self.dir, "plan.json")
        proc = subprocess.run(
            [sys.executable, SCRIPT, src, "--plan", plan_path, "--cut-policy", "widest"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(plan_path, "r", encoding="utf-8") as fh:
            plan_obj = json.load(fh)
        first = plan_obj["windows"][0]
        narrow = next(c for c in first["candidates"] if c["y"] == 170)

        # 1) 直接给 y 坐标列表
        cuts_list = os.path.join(self.dir, "cuts_list.json")
        with open(cuts_list, "w", encoding="utf-8") as fh:
            json.dump([narrow["y"]], fh)
        out1 = os.path.join(self.dir, "cuts_out")
        proc = subprocess.run(
            [sys.executable, SCRIPT, src, "-o", out1, "--cuts", cuts_list, "--json"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["slices"][0]["y_end"], 170)
        self.assertEqual(payload["slices"][0]["cut_type"], "blank")
        self.assertEqual(payload["cuts_source"], cuts_list)

        # 2) 在 plan 对象上加 selections，按候选 id 指定切缝
        plan_obj["selections"] = [{"seam": 1, "id": narrow["id"]}]
        sel_path = os.path.join(self.dir, "plan_sel.json")
        with open(sel_path, "w", encoding="utf-8") as fh:
            json.dump(plan_obj, fh, ensure_ascii=False)
        out2 = os.path.join(self.dir, "cuts_by_id")
        proc2 = subprocess.run(
            [sys.executable, SCRIPT, src, "-o", out2, "--cuts", sel_path, "--json"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        payload2 = json.loads(proc2.stdout)
        self.assertEqual(payload2["slices"][0]["y_end"], 170)

        # 3) 切点落在内容行 y=150（146..165 是内容）必须被拒绝
        bad_cuts = os.path.join(self.dir, "bad_cuts.json")
        with open(bad_cuts, "w", encoding="utf-8") as fh:
            json.dump([150], fh)
        proc3 = subprocess.run(
            [sys.executable, SCRIPT, src, "-o", os.path.join(self.dir, "bad_out"), "--cuts", bad_cuts],
            capture_output=True,
            encoding="utf-8",
            text=True,
        )
        self.assertEqual(proc3.returncode, 1)
        self.assertIn("不在当前切片窗口", proc3.stderr)
        self.assertIn("本窗口可选切点", proc3.stderr)

        # 4) --plan-after：在已选前缀切点之后刷新剩余窗口，seam 编号顺延
        after_path = os.path.join(self.dir, "plan_after.json")
        proc4 = subprocess.run(
            [sys.executable, SCRIPT, src, "--plan", after_path, "--plan-after", cuts_list],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc4.returncode, 0, proc4.stderr)
        with open(after_path, "r", encoding="utf-8") as fh:
            after_obj = json.load(fh)
        self.assertEqual(after_obj["prefix_cuts"], [170])
        self.assertEqual(after_obj["windows"][0]["seam"], 2)
        self.assertEqual(after_obj["windows"][0]["slice_start"], 170)

    def test_seam_preview_and_pdf_cli(self):
        src = os.path.join(self.dir, "tall.png")
        make_tall_image(src)
        out_dir = os.path.join(self.dir, "preview_slices")
        preview = os.path.join(self.dir, "seams.png")
        pdf = os.path.join(self.dir, "preview.pdf")
        proc = subprocess.run(
            [
                sys.executable,
                SCRIPT,
                src,
                "-o",
                out_dir,
                "--cut-policy",
                "widest",
                "--seam-preview",
                preview,
                "--pdf",
                pdf,
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["cut_policy"], "widest")
        self.assertEqual(payload["seam_preview"], preview)
        self.assertTrue(os.path.exists(pdf))
        n = payload["slice_count"]
        self.assertGreater(n, 1)
        self.assertEqual(payload["hard_cut_count"], 0)
        with Image.open(preview) as im:
            self.assertEqual(im.width, 120)
            self.assertEqual(im.height, 12 + (n - 1) * (34 + 140 + 12))
            self.assertEqual(im.mode, "RGB")


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""把竖长图按空白行切成多张可读切片，可选再拼成一个多页 PDF。

只用 Pillow 一个依赖。

用法：
    python smart_split_long_image.py 长图.jpg
    python smart_split_long_image.py 长图.jpg -o slices --ratio 1.5
    python smart_split_long_image.py 长图.jpg -o slices --pdf 长图-切片.pdf

作为库调用：
    from smart_split_long_image import smart_split_long_image
    paths = smart_split_long_image("长图.jpg", out_dir="slices", ratio=1.5, tolerance=12)
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional

from PIL import Image

__version__ = "0.1.0"

# 宽高比不超过这个值就不切
DEFAULT_ASPECT_LIMIT = 2.2
# 切片目标高度 = 宽度 × ratio
DEFAULT_RATIO = 1.5
# 一行内最亮与最暗像素的差值不超过它，就算“纯色空白行”
DEFAULT_TOLERANCE = 12
# 硬切时向上保留的重叠像素（上限），防止把一行字劈成两半
OVERLAP_CAP = 80


def smart_split_long_image(
    img_path: str,
    out_dir: str = "slices",
    ratio: float = DEFAULT_RATIO,
    tolerance: int = DEFAULT_TOLERANCE,
    fmt: Optional[str] = None,
    quiet: bool = False,
) -> List[str]:
    """把长图按“优先空白行、其次硬切留重叠”的策略切片。

    参数
    ----
    img_path : 输入图片路径。
    out_dir  : 切片输出目录（宽高比正常时不会创建）。
    ratio    : 目标切片高度 / 图片宽度，默认 1.5。
    tolerance: 判定空白行的整行亮度极差阈值，默认 12。
    fmt      : 切片格式 "png" / "jpg"；默认跟源文件一致，源为 jpg/jpeg 时用 jpg，否则 png。
    quiet    : 为 True 时不打印进度信息。

    返回
    ----
    切片路径列表；图片宽高比正常（无需切分）时返回 [img_path]。
    """
    if ratio <= 0:
        raise ValueError("ratio 必须大于 0")
    if tolerance < 0:
        raise ValueError("tolerance 不能为负数")

    if fmt is None:
        ext = os.path.splitext(img_path)[1].lower()
        fmt = "jpg" if ext in (".jpg", ".jpeg") else "png"
    fmt = fmt.lower().lstrip(".")
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt not in ("png", "jpg"):
        raise ValueError("fmt 只支持 png / jpg")

    img = Image.open(img_path)
    try:
        w, h = img.size

        # 宽高比正常则无需切图
        if h / w <= DEFAULT_ASPECT_LIMIT:
            if not quiet:
                print("图片比例正常，无需切分")
            return [img_path]

        gray = img.convert("L").tobytes()
        target_h = int(w * ratio)
        overlap = min(OVERLAP_CAP, target_h // 5)

        def is_blank_row(row_y: int) -> bool:
            start = row_y * w
            row = gray[start : start + w]
            return (max(row) - min(row)) <= tolerance

        def save_slice(box, out_path: str) -> None:
            part = img.crop(box)
            if fmt == "jpg" and part.mode != "RGB":
                part = part.convert("RGB")
            part.save(out_path)

        os.makedirs(out_dir, exist_ok=True)
        slices: List[str] = []
        y = 0
        idx = 1
        while y < h:
            if y + target_h >= h:
                cut_y = h
                next_y = h
            else:
                # 从目标切分点向上回溯最多 40% 高度，寻找纯色空白行
                search_min = y + int(target_h * 0.6)
                cut_y = None
                for cand_y in range(y + target_h, search_min, -1):
                    if is_blank_row(cand_y):
                        cut_y = cand_y
                        break
                if cut_y is not None:
                    next_y = cut_y
                else:
                    # 没找到空白行（例如长表格内部），硬切并保留重叠防丢字
                    cut_y = y + target_h
                    next_y = cut_y - overlap
            out_path = os.path.join(out_dir, f"slice_{idx:02d}.{fmt}")
            save_slice((0, y, w, cut_y), out_path)
            slices.append(out_path)
            y = next_y
            idx += 1

        if not quiet:
            print(f"已切分为 {len(slices)} 张图，保存在 {out_dir}/")
        return slices
    finally:
        img.close()


def slices_to_pdf(slice_paths: List[str], pdf_path: str, page_width_pt: float = 595.0) -> str:
    """把若干张同宽切片拼成一个多页 PDF：一片一页，无白边，页宽固定、页高等比。

    page_width_pt 默认 595（≈ A4 的 21cm 宽）。
    """
    if not slice_paths:
        raise ValueError("slice_paths 不能为空")
    images: List[Image.Image] = []
    try:
        width_px = None
        for p in slice_paths:
            im = Image.open(p)
            im.load()
            if im.mode != "RGB":
                im = im.convert("RGB")
            if width_px is None:
                width_px = im.width
            elif im.width != width_px:
                raise ValueError("所有切片必须等宽，才能用同一个分辨率导出 PDF")
            images.append(im)
        # Pillow 的 PDF 导出按 dpi 把像素换算成点：页宽(pt) = 宽(px) / dpi * 72
        dpi = width_px * 72.0 / page_width_pt
        parent = os.path.dirname(os.path.abspath(pdf_path))
        os.makedirs(parent, exist_ok=True)
        images[0].save(
            pdf_path,
            "PDF",
            save_all=True,
            append_images=images[1:],
            resolution=dpi,
        )
        return pdf_path
    finally:
        for im in images:
            im.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="smart_split_long_image",
        description="把竖长图按空白行切成多张可读切片（可选再拼成多页 PDF）",
    )
    p.add_argument("input", help="输入的长图路径")
    p.add_argument("-o", "--out-dir", default="slices", help="切片输出目录（默认 slices）")
    p.add_argument(
        "--ratio",
        type=float,
        default=DEFAULT_RATIO,
        help=f"目标切片高宽比（默认 {DEFAULT_RATIO}）",
    )
    p.add_argument(
        "--tolerance",
        type=int,
        default=DEFAULT_TOLERANCE,
        help=f"空白行亮度极差阈值（默认 {DEFAULT_TOLERANCE}）",
    )
    p.add_argument("--format", dest="fmt", choices=["png", "jpg"], default=None, help="切片格式（默认跟随源图）")
    p.add_argument("--pdf", default=None, metavar="PDF", help="可选：把所有切片再拼成一个多页 PDF")
    p.add_argument("-q", "--quiet", action="store_true", help="不打印进度")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        slices = smart_split_long_image(
            args.input,
            out_dir=args.out_dir,
            ratio=args.ratio,
            tolerance=args.tolerance,
            fmt=args.fmt,
            quiet=args.quiet,
        )
        if args.pdf:
            slices_to_pdf(slices, args.pdf)
            if not args.quiet:
                print(f"已导出 PDF：{args.pdf}（{len(slices)} 页）")
    except (OSError, ValueError) as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

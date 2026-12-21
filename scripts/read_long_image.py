#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""为 Agent 准备长图阅读材料。标准输出只给索引，识别文字始终作为待核对的输入数据。"""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
import io
import json
import re
import sys
import tempfile
from contextlib import redirect_stdout
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import List

from PIL import Image

from smart_split_long_image import (
    _collect_blank_bands, _flatten_to_rgb, _open_oriented, _plan_slices,
    _prepare_gray, smart_split_with_info,
)

# OCR 的长边和像素预算独立于阅读切片。限制送入检测模型的单次输入尺寸。
OCR_HEIGHT = 2560
REVIEW_SCORE = 0.80
# 位置、金额、日期、网址、标识符和命令参数常有一字之差。不要只用置信度筛选。
CHECK_TEXT = re.compile(r"[_@¥￥€£$]|://|--[a-zA-Z]|\d[.,:/年月日-]\d|\d{5,}|\d\s*元|[a-zA-Z]{2,}\s+[a-zA-Z]{2,}")


@dataclass
class Line:
    text: str
    score: float
    left: int
    top: int
    right: int
    bottom: int

    @property
    def cy(self):
        return (self.top + self.bottom) // 2


def _load_engine():
    # 只在需要时导入。无需额外安装即可执行原切片、PDF 和视觉阅读。
    from rapidocr_onnxruntime import RapidOCR
    engine = RapidOCR(use_angle_cls=False)
    # 放宽短行识别阈值，适当扩展检测框，避免漏掉独占一行的单字。
    return lambda data: engine(data, text_score=0.45, unclip_ratio=1.8)


def _same_position(a, b):
    """仅消除相邻 OCR 窗口在同一位置的重复框。不同位置出现的相同文本要保留。"""
    dx = min(a.right, b.right) - max(a.left, b.left)
    dy = min(a.bottom, b.bottom) - max(a.top, b.top)
    return (dx > 0.6 * min(a.right - a.left, b.right - b.left)
            and dy > 0.6 * min(a.bottom - a.top, b.bottom - b.top))


def _recognize(image, bands, engine):
    lines: List[Line] = []
    uncertain = []
    previous = []
    plan = _plan_slices(bands, image.height, OCR_HEIGHT, 0, "widest", min_blank_height=5)
    for top, bottom, _, overlap in plan:
        # PNG 字节兼容带中文路径、透明底和不同版本的本地 RapidOCR。
        with image.crop((0, top, image.width, bottom)) as part:
            part.thumbnail((2048, OCR_HEIGHT))
            scale_x, scale_y = image.width / part.width, (bottom - top) / part.height
            # 窄图、短尾页补白。部分引擎会按短边放大，或把扁图当作单行。
            size = max(part.width, part.height // 4), max(part.height, part.width // 4)
            with Image.new("RGB", size, "white") as tile, io.BytesIO() as data:
                tile.paste(part)
                tile.save(data, format="PNG", compress_level=1)
                rows, _ = engine(data.getvalue())
        current = []
        detected = False
        for box, text, score in rows or []:
            xs, ys = zip(*box)
            line = Line(text.strip(), round(float(score), 4),
                        max(0, round(min(xs) * scale_x)), top + max(0, round(min(ys) * scale_y)),
                        min(image.width, round(max(xs) * scale_x)),
                        min(bottom, top + round(max(ys) * scale_y)))
            if not line.text or line.right <= line.left or line.bottom <= line.top:
                continue
            detected = True
            other = None
            if overlap and line.top < top + overlap:
                other = next((old for old in previous if _same_position(old, line)), None)
            if other:
                if other.text != line.text:
                    uncertain.append((min(other.top, line.top), max(other.bottom, line.bottom)))
                # 优先保留离裁切边缘更远的框，再比较置信度。
                if (line.top - top, line.score) <= (top + overlap - other.bottom, other.score):
                    continue
                lines.remove(other)
                previous.remove(other)
            lines.append(line)
            current.append(line)
        previous = current
        if not detected:
            uncertain.append((top, bottom))
    lines.sort(key=lambda l: (l.cy, l.left))
    return lines, uncertain


def _dividers(gray, horizontal):
    """找横跨大部分区域的细分隔线，兼顾深色表头和浅色表格线。"""
    small = gray.resize((64, gray.height) if horizontal else (gray.width, 64),
                        getattr(Image, "Resampling", Image).BOX)
    if not horizontal:
        small = small.transpose(getattr(Image, "Transpose", Image).TRANSPOSE)
    pixels = small.tobytes()
    rows = [pixels[i:i + 64] for i in range(0, len(pixels), 64)]
    positions = []
    for i in range(3, len(rows) - 3):
        dark = light = edge = 0
        for a, b, c in zip(rows[i - 3], rows[i], rows[i + 3]):
            dark += a - b > 8 and c - b > 8
            light += b - a > 8 and b - c > 8
            edge += abs(a - c) > 90
        if max(dark, light, edge) >= 42 and (not positions or i - positions[-1] >= 9):
            positions.append(i)
    return positions


def _content_spans(height, bands):
    starts = [0] + [b.y_bottom + 1 for b in bands]
    ends = [b.y_top for b in bands] + [height]
    return zip(starts, ends)


def _inspect(image, bands):
    """返回大块非空白区及其中有横纵分隔线的表格候选，坐标均为原图像素。"""
    blocks, grids = [], []
    for top, bottom in _content_spans(image.height, bands):
        if bottom - top < max(48, image.width * 0.12):
            continue
        with image.crop((0, top, image.width, bottom)).convert("L") as gray:
            xs = _dividers(gray, False)
            ys = _dividers(gray, True) if len(xs) >= 3 else []
        ys = [top + y for y in ys if 10 < y < bottom - top - 10]
        if len(xs) >= 3 and ys:
            grids.append({"top": top, "bottom": bottom, "x": xs,
                          "y": [top] + ys + [bottom]})
        elif bottom - top >= image.width * 0.28:
            blocks.append((top, bottom))
    return blocks, grids


def _missed_content(height, bands, lines):
    """标出有可见内容却没有识别框的整行，避免只有部分文字读出时静默漏行。"""
    centers = [line.cy for line in lines]
    for top, bottom in _content_spans(height, bands):
        index = bisect_left(centers, top)
        if bottom - top >= 8 and (index == len(centers) or centers[index] >= bottom):
            yield top, bottom


def _draft(lines, grids):
    """普通行按阅读顺序输出，规则网格按行列输出制表符分隔的草稿。"""
    output = []
    pos = 0
    for grid in grids:
        while pos < len(lines) and lines[pos].cy < grid["top"]:
            output.append(lines[pos].text)
            pos += 1
        xs, ys = grid["x"], grid["y"]
        cells = [[[] for _ in xs[1:]] for _ in ys[1:]]
        while pos < len(lines) and lines[pos].cy < grid["bottom"]:
            line = lines[pos]
            col = bisect_right(xs[1:-1], (line.left + line.right) // 2)
            row = bisect_right(ys[1:-1], line.cy)
            cells[row][col].append(line.text)
            pos += 1
        output.extend("\t".join(" ".join(cell) for cell in row) for row in cells)
    output.extend(line.text for line in lines[pos:])
    return "\n".join(output) + "\n"


def _review_images(image, directory, ranges):
    """合并相邻疑点。过长范围分张查看，保留交叠和原图坐标。"""
    merged = []
    for top, bottom in sorted(ranges):
        top, bottom = max(0, top - 36), min(image.height, bottom + 36)
        if merged and top <= merged[-1][1] + 24:
            merged[-1] = (merged[-1][0], max(bottom, merged[-1][1]))
        else:
            merged.append((top, bottom))
    reviews = []
    for top, bottom in merged:
        while top < bottom:
            end = min(top + 1800, bottom)
            path = directory / f"check_{len(reviews) + 1:03d}.png"
            with image.crop((0, top, image.width, end)) as part:
                part.save(path)
            reviews.append({"path": str(path), "y_start": top, "y_end": end})
            if end == bottom:
                break
            top = end - 80
    return reviews


def _visual(source, directory, reason, table=False):
    result = smart_split_with_info(str(source), out_dir=str(directory / "slices"),
                                   quiet=True, fmt="png", cut_policy="widest",
                                   ratio=1.2 if table else 1.5, aspect_limit=0 if table else 2.2)
    return dict(result.to_dict(), mode="visual", reason=reason)


def _try_ocr(source, directory, mode):
    """返回文字索引；若需要逐片查看，则返回原因并先释放原图。"""
    with _open_oriented(str(source)) as oriented:
        image = _flatten_to_rgb(oriented)
    with image:
        gray, width = _prepare_gray(image, 0.03)
        bands = _collect_blank_bands(gray, width, image.height, 16, 5)
        del gray
        blocks, grids = _inspect(image, bands)
        if mode == "auto" and sum(b - a for a, b in blocks) > image.height * 0.25:
            return "连续图形或密集内容占比较高"
        # 部分版本的 OCR 引擎直接向 stdout 写日志，不能让它混入 JSON。
        try:
            with redirect_stdout(sys.stderr):
                engine = _load_engine()
                lines, uncertain = _recognize(image, bands, engine)
        except Exception as exc:
            return f"本地 OCR 不可用或识别失败（{type(exc).__name__}）"
        if not lines:
            return "没有识别到文字"
        low = [line for line in lines if line.score < REVIEW_SCORE]
        table = mode == "table" or bool(grids)
        ranges = uncertain + blocks + [(line.top, line.bottom) for line in low]
        ranges.extend((line.top, line.bottom) for line in lines if CHECK_TEXT.search(line.text))
        ranges.extend(_missed_content(image.height, bands, lines))
        ranges.extend((grid["top"], grid["bottom"]) for grid in grids)
        if mode == "table" or len(low) > 0.35 * len(lines):
            ranges = [(0, image.height)]
        draft, boxes = directory / "draft.txt", directory / "lines.json"
        draft.write_text(_draft(lines, grids), encoding="utf-8")
        boxes.write_text(json.dumps([asdict(l) for l in lines], ensure_ascii=False), encoding="utf-8")
        return {
            "mode": "table" if table else "text",
            "source": str(source), "width": image.width, "height": image.height,
            "draft": str(draft), "boxes": str(boxes), "line_count": len(lines),
            "low_confidence_count": len(low), "grids": grids,
            "review": _review_images(image, directory, ranges),
        }


def _read(source, directory, mode):
    if mode == "visual":
        return _visual(source, directory, "按要求逐片查看")
    with Image.open(source) as raw:
        too_large = raw.width * raw.height > 40_000_000
    if too_large:
        return _visual(source, directory, "超出本地 OCR 的整图内存预算", mode == "table")
    result = _try_ocr(source, directory, mode)
    if isinstance(result, str):
        return _visual(source, directory, result, mode == "table")
    return result


def main(argv=None):
    """从 argv 读取图片和任务，输出 JSON 阅读索引。成功返回 0，输入或输出错误返回 1。"""
    parser = argparse.ArgumentParser(description="长图阅读助手，输出 JSON 索引。OCR 结果为待核对草稿。")
    parser.add_argument("input", type=Path)
    parser.add_argument("--mode", choices=("auto", "text", "table", "visual"), default="auto",
                        help="自动判断、优先提取文字、核对整表，或只做视觉切片")
    parser.add_argument("-o", "--out-dir", type=Path, help="新建工作目录，默认使用独立临时目录")
    args = parser.parse_args(argv)
    try:
        source = args.input.resolve(strict=True)
        if args.out_dir:
            directory = args.out_dir.resolve()
            directory.mkdir(parents=True, exist_ok=False)
        else:
            directory = Path(tempfile.mkdtemp(prefix="long-read-")).resolve()
        result = _read(source, directory, args.mode)
        result["directory"] = str(directory)
        print(json.dumps(result))
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        print(f"无法读取长图或写入新目录：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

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
from importlib import metadata
import math
from pathlib import Path
from typing import List, Optional

from PIL import Image

if __package__:
    from . import smart_split_long_image as split, reading_layout as layout
else:
    import smart_split_long_image as split
    import reading_layout as layout

_draft = layout.draft

# OCR 的长边和像素预算独立于阅读切片。限制送入检测模型的单次输入尺寸。
OCR_HEIGHT = 2560
REVIEW_SCORE = 0.80
OCR_MAX_PIXELS = 40_000_000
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
    calibrated_score: Optional[float] = None

    @property
    def cy(self):
        return (self.top + self.bottom) // 2


def _load_engine():
    # 只在需要时导入。无需额外安装即可执行原切片、PDF 和视觉阅读。
    from rapidocr_onnxruntime import RapidOCR
    engine = RapidOCR(use_angle_cls=False)
    version = metadata.version("rapidocr-onnxruntime")

    def recognize(data):
        # 旧版的单字原始分数不超过 0.5，在完成校准后再应用统一阈值。
        threshold = .225 if version == "1.2.3" else .45
        return engine(data, text_score=threshold, unclip_ratio=1.8)

    recognize.ocr_version = version
    return recognize


def _calibrate(raw, text, version):
    # RapidOCR 1.2.3 的 CTC 解码对 conf_list + [1e-50] 求均值。
    # 只校正已核实版本。保留原始分数，长度按 strip 之前的 OCR 串计算。
    if not math.isfinite(raw) or not 0 <= raw <= 1:
        return 0.
    if version == "1.2.3" and text:
        return min(1., raw * (len(text) + 1) / len(text))
    return raw


def _same_position(a, b):
    """仅消除相邻 OCR 窗口在同一位置的重复框。不同位置出现的相同文本要保留。"""
    dx = min(a.right, b.right) - max(a.left, b.left)
    dy = min(a.bottom, b.bottom) - max(a.top, b.top)
    return (dx > 0.6 * min(a.right - a.left, b.right - b.left)
            and dy > 0.6 * min(a.bottom - a.top, b.bottom - b.top))


def _recognize(image, bands, engine, visual=()):
    lines: List[Line] = []
    uncertain = []
    previous = []
    version = getattr(engine, "ocr_version", None)
    plan = split._plan_slices(bands, image.height, OCR_HEIGHT, 0, "widest", min_blank_height=5)
    for top, bottom, _, overlap in plan:
        if any(a <= top and b >= bottom for a, b in visual):
            previous = []
            continue
        # PNG 字节兼容带中文路径、透明底和不同版本的本地 RapidOCR。
        with image.crop((0, top, image.width, bottom)) as part:
            for a, b in visual:
                if a < bottom and b > top:
                    part.paste("white", (0, max(0, a - top), image.width, min(bottom, b) - top))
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
            calibrated = _calibrate(float(score), text, version)
            if calibrated < .45:
                continue
            line = Line(text.strip(), round(float(score), 6),
                        max(0, round(min(xs) * scale_x)), top + max(0, round(min(ys) * scale_y)),
                        min(image.width, round(max(xs) * scale_x)),
                        min(bottom, top + round(max(ys) * scale_y)), round(calibrated, 6))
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
                if (line.top - top, line.calibrated_score) <= (top + overlap - other.bottom, other.calibrated_score):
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
        if bottom - top > 150_000 or image.width > 100_000:
            blocks.append((top, bottom))
            continue
        region = (0, top, image.width, bottom)
        # 在原图上直接做区域缩略，避免为整张大表再分配同尺寸 RGB 缓冲。
        with image.resize((image.width, 64), Image.Resampling.BOX, box=region) as strip:
            xs = _dividers(strip.convert("L"), False)
        ys = []
        if len(xs) >= 3:
            with image.resize((64, bottom - top), Image.Resampling.BOX, box=region) as strip:
                ys = _dividers(strip.convert("L"), True)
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


def _visual(source, directory, reason, table=False, max_pixels=split.DEFAULT_MAX_PIXELS):
    result = split.smart_split_with_info(str(source), out_dir=str(directory / "slices"),
                                        quiet=True, fmt="png", cut_policy="smart",
                                        ratio=1.2 if table else 1.5, aspect_limit=0 if table else 2.2,
                                        max_pixels=max_pixels)
    report = dict(result.to_dict(), mode="visual", reason=reason)
    if result.was_split:
        # 从切片生成全局索引，不重新解码整张原图。去掉每片顶部重复区域。
        scale = min(1., 540 / result.width, 1600 / result.height)
        w, h = max(1, round(result.width * scale)), max(1, round(result.height * scale))
        path = directory / "overview.png"
        with Image.new("RGB", (w, h), "white") as overview:
            for item in result.slices:
                y = round((item.y_start + item.overlap_top) * scale)
                y2 = round(item.y_end * scale)
                if y2 > y:
                    with split._pillow_pixel_limit(max_pixels), Image.open(item.path) as page:
                        with page.crop((0, item.overlap_top, page.width, page.height)) as crop:
                            crop.thumbnail((w, y2 - y))
                            with split._flatten_to_rgb(crop) as rgb:
                                overview.paste(rgb.resize((w, y2 - y)), (0, y))
            overview.save(path)
        report["overview"] = str(path)
    return report


def _review_ranges(mode, level, height, lines, blocks, grids, uncertain, missed):
    low = [line for line in lines if line.calibrated_score < REVIEW_SCORE]
    suspect = [(line.top, line.bottom) for line in lines
               if line.calibrated_score < (.65 if level == "fast" else REVIEW_SCORE)
               or CHECK_TEXT.search(line.text)]
    ranges = [*uncertain, *blocks, *suspect, *missed]
    ranges.extend((grid["top"], grid["bottom"]) for grid in grids)
    if level == "strict" or mode == "table" or (level != "fast" and len(low) > .35 * len(lines)):
        ranges = [(0, height)]
    return ranges, len(low)


def _coverage(reviews):
    covered = last = 0
    for part in reviews:
        covered += max(0, part["y_end"] - max(last, part["y_start"]))
        last = max(last, part["y_end"])
    return covered


def _field_checks(lines, grids):
    """按原图位置列出低分框和重点核对项，附上可定位的表格行列号。"""
    result = []
    for n, line in enumerate(lines, 1):
        low = line.calibrated_score < REVIEW_SCORE
        critical = bool(CHECK_TEXT.search(line.text))
        if not (low or critical):
            continue
        entry = dict(box=n, top=line.top, bottom=line.bottom, left=line.left, right=line.right,
                     low=low, critical=critical)
        for number, grid in enumerate(grids, 1):
            if grid["top"] <= line.cy < grid["bottom"]:
                entry.update(table=number, row=bisect_right(grid["y"], line.cy),
                             column=1 + bisect_right(grid["x"][1:-1], (line.left + line.right) // 2))
                break
        result.append(entry)
    return result


def _try_ocr(source, directory, mode, level="standard", max_pixels=split.DEFAULT_MAX_PIXELS):
    """混合阅读先辨认大块插图，保留原坐标。缺少 OCR 时返回可读的回退原因。"""
    with split._pillow_pixel_limit(max_pixels):
        oriented = split._open_oriented(str(source), max_pixels)
    if oriented.mode == "RGB":
        image = oriented
    else:
        with oriented:
            image = split._flatten_to_rgb(oriented)
    with image:
        bands = split._scan_bands(image, .03, 16, 5)
        blocks, grids = _inspect(image, bands)
        visual = []
        if mode in ("auto", "hybrid") and blocks:
            excluded = set(blocks)
            has_text_regions = any(b - a >= 8 and (a, b) not in excluded
                                   for a, b in _content_spans(image.height, bands))
            if not has_text_regions:
                return "连续图形或密集内容占比较高，逐片查看"
            visual = blocks
        try:
            with redirect_stdout(sys.stderr):
                engine = _load_engine()
                lines, uncertain = _recognize(image, bands, engine, visual)
        except Exception as exc:
            # 不同 ONNX 后端还会抛出自定义异常。只在引擎初始化和识别边界回退。
            return f"本地 OCR 不可用或识别失败（{type(exc).__name__}）"
        if not lines:
            return "没有识别到文字"
        if mode == "chat":
            grids = []
            draft_text, messages, check = layout.chat_draft(image, lines)
            uncertain.extend(check)
            (directory / "messages.json").write_text(
                json.dumps(messages, ensure_ascii=False, indent=2), encoding="utf-8")
            actual = "chat"
        else:
            if mode in ("auto", "hybrid", "table"):
                grids = sorted(grids + layout.infer_tables(lines, image.width, grids),
                               key=lambda g: g["top"])
            draft_text = _draft(lines, grids, image.width, join=level != "strict" and mode != "table",
                                barriers=[a for a, b in visual])
            actual = ("hybrid" if visual or mode == "hybrid" else
                      "table" if mode == "table" or grids else "text")
        missed = list(_missed_content(image.height, bands, lines))
        ranges, low_count = _review_ranges(mode, level, image.height, lines, blocks, grids,
                                           uncertain, missed)
        draft, boxes = directory / "draft.txt", directory / "lines.json"
        draft.write_text(draft_text, encoding="utf-8")
        boxes.write_text(json.dumps([asdict(l) for l in lines], ensure_ascii=False), encoding="utf-8")
        reviews = _review_images(image, directory, ranges)
        covered = _coverage(reviews)
        version = getattr(engine, "ocr_version", None)
        report = {
            "mode": actual, "source": str(source), "width": image.width, "height": image.height,
            "draft": str(draft), "boxes": str(boxes), "line_count": len(lines),
            "ocr_version": version, "score_calibration": "ctc-1.2.3" if version == "1.2.3" else "none",
            "low_confidence_count": low_count, "grids": grids, "review": reviews,
            "visual_regions": [{"y_start": a, "y_end": b} for a, b in visual],
            "review_fraction": round(covered / image.height, 4),
            "review_pixels": sum(r["y_end"] - r["y_start"] for r in reviews) * image.width,
        }
        checks = _field_checks(lines, grids)
        if checks:
            path = directory / "checks.json"
            path.write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8")
            report["checks"] = str(path)
        if mode == "chat":
            report["messages"] = str(directory / "messages.json")
        return report


def _read(source, directory, mode, level="standard", max_pixels=split.DEFAULT_MAX_PIXELS):
    if mode == "visual":
        return _visual(source, directory, "按要求逐片查看", max_pixels=max_pixels)
    with split._pillow_pixel_limit(max_pixels), Image.open(source) as raw:
        too_large = raw.width * raw.height > OCR_MAX_PIXELS
    if too_large:
        return _visual(source, directory, "超出本地 OCR 的整图内存预算", mode == "table", max_pixels)
    result = _try_ocr(source, directory, mode, level, max_pixels)
    if isinstance(result, str):
        return _visual(source, directory, result, mode == "table", max_pixels)
    return result


def main(argv=None):
    """读取图片和任务，输出 JSON 索引。成功返回 0，输入或输出错误返回 1。"""
    parser = argparse.ArgumentParser(description="长图阅读助手，OCR 结果为待核对草稿。", allow_abbrev=False)
    parser.add_argument("input", type=Path)
    parser.add_argument("--mode", choices=("auto", "hybrid", "text", "table", "chat", "visual"),
                        default="auto", help="自动、图文混排、文字、表格、对话或逐片看图")
    parser.add_argument("--review-level", choices=("fast", "standard", "strict"), default="standard",
                        help="精简、常规或全图核验；明确指定 table 时始终核验整图")
    parser.add_argument("--max-pixels", type=int, default=split.DEFAULT_MAX_PIXELS)
    parser.add_argument("--brief", action="store_true", help="标准输出只列索引路径和数量，完整结果见 index.json")
    parser.add_argument("-o", "--out-dir", type=Path, help="新建工作目录，默认使用独立临时目录")
    args = parser.parse_args(argv)
    try:
        source = args.input.resolve(strict=True)
        if args.out_dir:
            directory = args.out_dir.resolve()
            directory.mkdir(parents=True, exist_ok=False)
        else:
            directory = Path(tempfile.mkdtemp(prefix="long-read-")).resolve()
        result = _read(source, directory, args.mode, args.review_level, args.max_pixels)
        result.update(directory=str(directory), requested_mode=args.mode,
                      review_level=args.review_level)
        # 索引保留在工作目录。命令行输出仅供 Agent 定位文件。
        index = directory / "index.json"
        result["index"] = str(index)
        index.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.brief:
            for key, count in (("grids", "grid_count"), ("visual_regions", "visual_region_count"),
                               ("review", "review_count"), ("slices", "slice_count")):
                if key in result:
                    result[count] = len(result.pop(key))
        print(json.dumps(result))
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        print(f"无法读取长图或写入新目录：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    split._configure_output()
    raise SystemExit(main())

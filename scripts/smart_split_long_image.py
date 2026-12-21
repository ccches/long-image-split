#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""把竖长图按空白带切成多张可读切片，可选再拼成一个多页 PDF。

只用 Pillow + 标准库。

用法：
    python smart_split_long_image.py 长图.png
    python smart_split_long_image.py 长图.jpg -o slices --ratio 1.5 --json
    python smart_split_long_image.py 长图.png -o slices --pdf 长图-切片.pdf
    python smart_split_long_image.py 长图.jpg --cut-policy widest --seam-preview seams.png
    python smart_split_long_image.py 长图.jpg --plan plan.json          # 只出候选计划，不切片
    python smart_split_long_image.py 长图.jpg -o slices --cuts cuts.json  # 按指定切点切片

作为库调用：
    from smart_split_long_image import smart_split_long_image, smart_split_with_info, slices_to_pdf
    paths = smart_split_long_image("长图.png", out_dir="slices", ratio=1.5, tolerance=12)
"""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
import math
from pathlib import Path
import shutil
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import json
import os
import re
import sys
from typing import Any, Dict, Iterator, List, Optional, Tuple
import warnings

from PIL import Image, ImageDraw, ImageFont, ImageOps

__version__ = "1.0.0"

# 宽高比不超过这个值就不切（可通过 aspect_limit / --force 覆盖）
DEFAULT_ASPECT_LIMIT = 2.2
# 切片目标高度 = 宽度 × ratio
DEFAULT_RATIO = 1.5
# 空白带内最亮与最暗像素的差值不超过它，就算“纯色空白带”
DEFAULT_TOLERANCE = 12
# 空白带最小连续高度（像素），防止误切进字符内部 1px 缝隙或细水平线
DEFAULT_MIN_BLANK_HEIGHT = 6
# 判定空白行时忽略左右边缘的比例（绕开滚动条、窗口边框、阴影）
DEFAULT_MARGIN_RATIO = 0.03
# 最后一片如果不足目标高度的该比例，直接并入上一片，避免极矮残片
DEFAULT_TAIL_MERGE_RATIO = 0.2
# 硬切时向上保留的重叠像素（上限），防止把一行字劈成两半
OVERLAP_CAP = 80
# JPEG 导出画质（高于 Pillow 默认 75，且关闭色度下采样，保证小字清晰）
DEFAULT_JPEG_QUALITY = 92
# 默认允许的最大像素数（5 亿像素，适配超长高分图；传 0 表示不限制）
DEFAULT_MAX_PIXELS = 500_000_000
PDF_BATCH_PIXELS = 16_000_000
# 窗口内多条候选空白带时的选择策略
# default：原有行为，取窗口内最靠下的一条；widest：取最宽的一条；mid：取中点最接近目标片高的一条
CUT_POLICIES = ("default", "widest", "mid", "smart")
DEFAULT_CUT_POLICY = "default"
# 切缝核验图 / 候选接触表：切口上下各取多少像素放大
SEAM_PREVIEW_SPAN = 70
# 接触表标题栏高度与单元间距
SHEET_LABEL_HEIGHT = 34
SHEET_GAP = 12

_SLICE_FILE_RE = re.compile(r"^slice_\d+\.(png|jpe?g)$", re.IGNORECASE)


@dataclass
class BlankBand:
    """一条合格的连续空白带。y_top / y_bottom 均包含，center 为切点（与旧版中点公式一致）。"""

    y_top: int
    y_bottom: int
    height: int
    center: int


@dataclass
class SliceInfo:
    """单张切片的元数据。"""

    index: int
    path: str
    y_start: int
    y_end: int
    width: int
    height: int
    cut_type: str  # "original" | "blank" | "hard" | "eof"
    overlap_top: int


@dataclass
class SplitResult:
    """切分结果（含原图信息与所有切片元数据）。"""

    source: str
    width: int
    height: int
    was_split: bool
    slices: List[SliceInfo]
    cut_policy: str = DEFAULT_CUT_POLICY

    @property
    def paths(self) -> List[str]:
        return [s.path for s in self.slices]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "width": self.width,
            "height": self.height,
            "was_split": self.was_split,
            "slice_count": len(self.slices),
            "hard_cut_count": sum(1 for s in self.slices if s.cut_type == "hard"),
            "cut_policy": self.cut_policy,
            "slices": [asdict(s) for s in self.slices],
        }


def _path_key(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _preflight(inputs, outputs, overwrite=False, stale=()):
    """在写入前统一检查路径、目录、软链接和同一文件的不同名字。"""
    seen = set()
    ids = set()
    destinations = set()
    for kind, paths in (("input", inputs), ("output", outputs), ("clean", stale)):
        for path in paths:
            key = _path_key(path)
            exists = os.path.lexists(path)
            identity = None
            if exists:
                st = os.stat(path)
                if st.st_ino:
                    identity = (st.st_dev, st.st_ino)
            if kind != "input":
                if key in seen or (identity and identity in ids):
                    raise ValueError(f"输入、输出或清理路径冲突：{path}")
                if exists and (os.path.islink(path) or not os.path.isfile(path)):
                    raise ValueError(f"拒绝改写链接或非普通文件：{path}")
                if kind == "output":
                    if exists and not overwrite:
                        raise FileExistsError(f"输出已存在，请换路径或显式指定 --overwrite：{path}")
                    destinations.add(key)
            seen.add(key)
            if identity:
                ids.add(identity)
    parents = {parent for dest in destinations for parent in Path(dest).parents}
    for parent in parents:
        if str(parent) in destinations or (parent.exists() and not parent.is_dir()):
            raise ValueError(f"输出目录与文件冲突：{parent}")


@contextmanager
def _staged(path, overwrite):
    """先写入同目录临时文件。默认以独占方式发布，避免并行运行覆盖文件。"""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent, suffix=Path(path).suffix)
    os.close(fd)
    try:
        yield tmp
        if overwrite:
            os.replace(tmp, path)
        else:
            try:
                os.link(tmp, path)
            except FileExistsError:
                raise
            except OSError:  # 不支持硬链接的文件系统
                with open(tmp, "rb") as src, open(path, "xb") as dst:
                    shutil.copyfileobj(src, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


_PIXEL_LOCK = threading.RLock()


@contextmanager
def _pillow_pixel_limit(max_pixels: Optional[int]) -> Iterator[None]:
    """临时调整 Pillow 的像素上限，退出后恢复原状。"""
    if max_pixels is None:
        yield
        return
    if max_pixels < 0:
        raise ValueError("max_pixels 不能为负数（传 0 表示不限制）")

    with _PIXEL_LOCK:
        old_limit = Image.MAX_IMAGE_PIXELS
        try:
            Image.MAX_IMAGE_PIXELS = max_pixels or None
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", Image.DecompressionBombWarning)
                yield
        finally:
            Image.MAX_IMAGE_PIXELS = old_limit


def _open_oriented(img_path: str, max_pixels=DEFAULT_MAX_PIXELS) -> Image.Image:
    """打开图片并按 EXIF 方向自动摆正，返回一个可独立关闭的 Image。"""
    raw = Image.open(img_path)
    try:
        if max_pixels and raw.width * raw.height > max_pixels:
            raise Image.DecompressionBombError(f"{raw.width} × {raw.height} 超过 {max_pixels} 像素")
        raw.load()
        if raw.getexif().get(274, 1) != 1:
            ImageOps.exif_transpose(raw, in_place=True)
        return raw
    except Exception:
        raw.close()
        raise


def _has_transparency(img: Image.Image) -> bool:
    if img.mode in ("RGBA", "LA", "PA"):
        return True
    if img.mode == "P" and "transparency" in img.info:
        return True
    return False


def _flatten_to_rgb(img: Image.Image, bg: Tuple[int, int, int] = (255, 255, 255)) -> Image.Image:
    """把任意模式图片转为 RGB；带透明通道时铺白底，避免透明变黑。"""
    if _has_transparency(img):
        rgba = img.convert("RGBA")
        try:
            canvas = Image.new("RGB", rgba.size, bg)
            canvas.paste(rgba, mask=rgba.getchannel("A"))
            return canvas
        finally:
            rgba.close()
    if img.mode == "RGB":
        return img.copy()
    return img.convert("RGB")


def _prepare_gray(img: Image.Image, margin_ratio: float) -> Tuple[bytes, int]:
    """把图片转成用于空白带判定的灰度字节串，并裁掉左右 margin 边缘。

    返回 (gray_bytes, inner_w)；带透明通道的图片先铺白底，避免透明区被当成深色。
    """
    w, h = img.size
    if _has_transparency(img):
        flat = _flatten_to_rgb(img)
        try:
            gray_img = flat.convert("L")
        finally:
            flat.close()
    else:
        gray_img = img.convert("L")

    try:
        margin_px = int(w * margin_ratio)
        if margin_px > 0 and (w - 2 * margin_px) >= 16:
            cropped_gray = gray_img.crop((margin_px, 0, w - margin_px, h))
            try:
                return cropped_gray.tobytes(), cropped_gray.width
            finally:
                cropped_gray.close()
        return gray_img.tobytes(), w
    finally:
        gray_img.close()


def _scan_bands(img, margin, tolerance, min_height):
    """分条扫描。只保留少量灰度行，跨条带的空白行连续计数。"""
    step = max(1, 2_000_000 // img.width)

    def rows():
        for start in range(0, img.height, step):
            with img.crop((0, start, img.width, min(img.height, start + step))) as part:
                data, width = _prepare_gray(part, margin)
            for i in range(0, len(data), width):
                yield data[i:i + width]

    return _bands_from_rows(rows(), tolerance, min_height)


def _collect_blank_bands(
    gray: bytes,
    inner_w: int,
    h: int,
    tolerance: int,
    min_blank_height: int,
) -> List[BlankBand]:
    """一次扫描整张图，按“连续行的整体亮度极差 ≤ tolerance”划分并保留足够高的空白带。"""
    return _bands_from_rows((gray[i:i + inner_w] for i in range(0, h * inner_w, inner_w)),
                            tolerance, min_blank_height)


def _bands_from_rows(rows, tolerance, min_blank_height):
    bands: List[BlankBand] = []
    cur_top: Optional[int] = None
    cur_bottom = 0
    cur_lo = 255
    cur_hi = 0

    def close_band(top: int, bottom: int) -> None:
        if bottom - top + 1 >= min_blank_height:
            bands.append(
                BlankBand(
                    y_top=top,
                    y_bottom=bottom,
                    height=bottom - top + 1,
                    center=(top + bottom + 1) // 2,
                )
            )

    for row_y, row in enumerate(rows):
        lo = min(row)
        hi = max(row)
        if (hi - lo) > tolerance:
            if cur_top is not None:
                close_band(cur_top, cur_bottom)
                cur_top = None
            continue

        if cur_top is None:
            cur_top = row_y
            cur_bottom = row_y
            cur_lo, cur_hi = lo, hi
            continue

        new_lo = min(cur_lo, lo)
        new_hi = max(cur_hi, hi)
        if (new_hi - new_lo) <= tolerance:
            cur_bottom = row_y
            cur_lo, cur_hi = new_lo, new_hi
        else:
            # 相邻两段都是纯色行但亮度跳变（如深色条紧挨浅色空白）：拆成两条空白带
            close_band(cur_top, cur_bottom)
            cur_top = cur_bottom = row_y
            cur_lo, cur_hi = lo, hi

    if cur_top is not None:
        close_band(cur_top, cur_bottom)
    return bands


def _candidates_in_window(
    bands: List[BlankBand],
    y_start: int,
    target_h: int,
    h: int,
    min_blank_height: int = DEFAULT_MIN_BLANK_HEIGHT,
) -> List[BlankBand]:
    """取出与当前切片窗口 [y_start + 0.6*target_h, y_start + target_h] 相交的空白带。

    对超出窗口的超大空白区域（例如整张纯色图），按旧版“上下各多看一点”的范围
    (extension = max(2*min_blank_height, target_h//10)) 截断后再取中点，避免切点跳到
    远离窗口的位置；完全落在窗口内的普通空白带保持原始上下界与中点不变。
    """
    lo = y_start + int(target_h * 0.6)
    hi = min(h - 1, y_start + target_h)
    if lo > hi:
        return []
    ext = max(min_blank_height * 2, target_h // 10)
    win_top = max(0, lo - ext)
    win_bottom = min(h - 1, hi + ext)
    result: List[BlankBand] = []
    left, right = 0, len(bands)
    while left < right:
        middle = (left + right) // 2
        if bands[middle].y_bottom < lo:
            left = middle + 1
        else:
            right = middle
    for i in range(left, len(bands)):
        b = bands[i]
        if b.y_top > hi:
            break
        eff_top = max(b.y_top, win_top)
        eff_bottom = min(b.y_bottom, win_bottom)
        if eff_bottom < eff_top:
            continue
        center = (eff_top + eff_bottom + 1) // 2
        if y_start < center < h:
            result.append(
                BlankBand(
                    y_top=eff_top,
                    y_bottom=eff_bottom,
                    height=eff_bottom - eff_top + 1,
                    center=center,
                )
            )
    return result


def _choose_candidate(
    candidates: List[BlankBand],
    policy: str,
    target_y: int,
) -> Optional[BlankBand]:
    """按策略从候选空白带中选一条。"""
    if not candidates:
        return None
    if policy == "default":
        # 旧行为：从窗口底部向上回溯，遇到的第一条（最靠下）
        return max(candidates, key=lambda b: (b.center, b.height))
    if policy == "widest":
        # 先看空白带高度，并列时取更靠近目标片高的（更靠下）
        return max(candidates, key=lambda b: (b.height, b.center))
    if policy == "mid":
        # 中点最接近目标片高者；并列取更宽、再取更靠下
        return min(candidates, key=lambda b: (abs(b.center - target_y), -b.height, -b.center))
    raise ValueError(f"未知 cut_policy：{policy}")


def _grid_gap(img, lo, hi, clear):
    """无整行留白时寻找只剩细竖线的稳定行带。仍按硬切处理以保留核验重叠。"""
    width = min(768, img.width)
    span = hi - lo
    if span < 8 or width < 40:
        return None
    with img.resize((width, span), Image.Resampling.BOX, box=(0, lo, img.width, hi)) as strip:
        with _flatten_to_rgb(strip) as rgb:
            gray = rgb.convert("L")
    hist = gray.histogram()
    bg = max(range(256), key=hist.__getitem__)
    if hist[bg] < width * span * .45:
        return None
    mask = gray.point([int(abs(i - bg) > 14) for i in range(256)]).tobytes()
    prev, start, chosen = None, 0, None
    for y in range(span + 1):
        row = mask[y * width:(y + 1) * width]
        if row == prev:
            continue
        if prev and y - start >= 5 and prev.count(1) <= width * .12:
            strokes = re.findall(b"\x01+", prev)
            if 3 <= len(strokes) <= 24 and max(map(len, strokes)) <= max(3, width * .018):
                mid = lo + (start + y) // 2
                if clear(mid):
                    chosen = mid
        prev, start = row, y
    return chosen


def _cut_features(img, bands, target_h, boxes):
    """给卡片内部空白、疑似标题下方空白打分。文字框以原图坐标为准。"""
    blocked = []
    for box in boxes or []:
        if not isinstance(box, dict) or any(type(box.get(k)) is not int for k in ("top", "bottom")):
            raise ValueError("boxes 必须包含整数 top、bottom")
        if not 0 <= box["top"] < box["bottom"] <= img.height:
            raise ValueError("文字框超出原图范围")
        blocked.append((box["top"], box["bottom"]))
    blocked.sort()
    starts, ends = [], []
    for top, bottom in blocked:
        if ends and top < ends[-1]:
            ends[-1] = max(ends[-1], bottom)
        else:
            starts.append(top)
            ends.append(bottom)
    costs = {}
    for i, band in enumerate(bands):
        y = min(img.height - 1, band.center)
        with img.crop((0, y, img.width, y + 1)) as strip:
            with _flatten_to_rgb(strip) as rgb:
                center = rgb.getpixel((img.width // 2, 0))
                edges = [rgb.getpixel((x, 0)) for x in (0, img.width - 1)]
        cost = 0.0
        if all(max(abs(a - b) for a, b in zip(edge, center)) > 14 for edge in edges):
            cost += 1.6
        if i:
            last = bands[i - 1]
            # 大间隔后的单行标题尽量留给下一页。
            if (last.height > band.height * 1.6 and
                    0 < band.y_top - last.y_bottom < target_h * 0.08):
                cost += 0.85
        costs[band.y_top] = cost
    tops = [b.y_top for b in bands]

    def penalty(candidate):
        key = tops[bisect_right(tops, candidate.y_top) - 1]
        return costs[key]

    def clear(y):
        pos = bisect_left(starts, y) - 1
        return pos < 0 or y >= ends[pos]

    return penalty, clear, lambda lo, hi: _grid_gap(img, lo, hi, clear)


def _smart_path(bands, start, h, target_h, limit, min_blank, overlap, features):
    """按页做有界动态规划。合并相同起点，每层只保留得分最好的 32 条路径。"""
    penalty, clear, grid_gap = features or (lambda c: 0, lambda y: True, lambda lo, hi: None)
    frontier = {start: (0., None)}
    best = math.inf
    final = None
    while frontier:
        following = {}
        for y, (score, chain) in frontier.items():
            if score >= best:
                continue
            if h - y <= limit:
                size = (h - y) / target_h
                total = score + max(0., .57 - size) * 4 + abs(1 - size) * .3
                if total < best:
                    best, final = total, (chain, (y, h, "eof"))
                continue
            options = []
            for band in _candidates_in_window(bands, y, target_h, h, min_blank):
                if not clear(band.center):
                    continue
                distance = abs(1 - (band.center - y) / target_h)
                gap = min(1., band.height / max(min_blank * 2, target_h * .09))
                cost = 1 + .95 * distance + 1.35 * (1 - gap) + penalty(band)
                options.append((cost, band.center, band.center, "blank"))
            if not options:
                # 无留白时尽量避开 OCR 框。找不到安全切口仍保留重叠。
                lo, hi = y + int(.7 * target_h), y + target_h
                cut = grid_gap(lo, hi)
                if cut is None:
                    cut = next((trial for trial in range(hi, lo, -1) if clear(trial)), hi)
                options.append((7., cut - overlap, cut, "hard"))
            for cost, nxt, cut, kind in options:
                if score + cost < following.get(nxt, (math.inf,))[0]:
                    following[nxt] = (score + cost, (chain, (y, cut, kind)))
        frontier = dict(sorted(following.items(), key=lambda item: item[1][0])[:32])
    path = []
    while final:
        final, step = final
        path.append(step)
    return reversed(path)


def _plan_slices(
    bands: List[BlankBand],
    h: int,
    target_h: int,
    tail_merge_ratio: float,
    cut_policy: str = DEFAULT_CUT_POLICY,
    explicit_cuts: Optional[List[int]] = None,
    min_blank_height: int = DEFAULT_MIN_BLANK_HEIGHT,
    features=None,
) -> List[Tuple[int, int, str, int]]:
    """规划每一张切片的 (y_start, y_end, cut_type, overlap_top)。

    explicit_cuts：可选，依次指定第 1、2、… 条切缝的绝对 y；指定切点必须落在当前窗口
    的合格空白带内，否则报错。指定完后其余切缝继续按 cut_policy 自动规划。
    """
    overlap = min(OVERLAP_CAP, target_h // 5)
    merge_limit = int(target_h * (1.0 + tail_merge_ratio))
    plan: List[Tuple[int, int, str, int]] = []
    pending: List[int] = list(explicit_cuts or [])

    y = 0
    prev_overlap = 0
    while y < h:
        remaining = h - y
        if remaining <= target_h or (tail_merge_ratio > 0 and remaining <= merge_limit):
            if pending:
                raise ValueError(
                    f"还有 {len(pending)} 个指定切点未使用（下一个 y={pending[0]}）："
                    f"剩余 {remaining}px 已作为最后一片，不再需要切点"
                )
            plan.append((y, h, "eof", prev_overlap))
            break

        if not pending and cut_policy == "smart":
            for start, end, kind in _smart_path(bands, y, h, target_h, merge_limit,
                                               min_blank_height, overlap, features):
                plan.append((start, end, kind, prev_overlap))
                prev_overlap = overlap if kind == "hard" else 0
            break
        candidates = _candidates_in_window(bands, y, target_h, h, min_blank_height)

        if pending:
            requested = pending[0]
            if type(requested) is not int or not y < requested < h:
                raise ValueError(f"切点必须是递增的有效整数坐标：{requested}")
            if features and not features[1](requested):
                raise ValueError(f"指定切点 y={requested} 穿过文字框")
            matched = next((b for b in candidates if b.y_top <= requested <= b.y_bottom), None)
            if matched is None:
                options = ", ".join(f"{b.center}(y={b.y_top}..{b.y_bottom})" for b in candidates) or "无"
                lo = y + int(target_h * 0.6)
                hi = min(h - 1, y + target_h)
                raise ValueError(
                    f"指定切点 y={requested} 不在当前切片窗口 {lo}..{hi} 的合格空白带内；"
                    f"本窗口可选切点：{options}"
                )
            plan.append((y, requested, "blank", prev_overlap))
            y = requested
            prev_overlap = 0
            pending.pop(0)
            continue

        chosen = _choose_candidate(candidates, cut_policy, y + target_h)
        if chosen is not None:
            plan.append((y, chosen.center, "blank", prev_overlap))
            y = chosen.center
            prev_overlap = 0
        else:
            cut_y = min(h, y + target_h)
            next_y = cut_y - overlap
            if next_y <= y:
                # 极端情况下避免无法前进
                next_y = cut_y
                applied_overlap = 0
            else:
                applied_overlap = overlap
            plan.append((y, cut_y, "hard", prev_overlap))
            y = next_y
            prev_overlap = applied_overlap

    if pending:
        raise ValueError(f"指定切点多出 {len(pending)} 个，未被使用：{pending}")
    return plan


def _load_draw_font(size: int = 22) -> Any:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1 没有 size 参数
        return ImageFont.load_default()


def _paste_crop_with_margin(
    source_rgb: Image.Image,
    cell_w: int,
    crop_top: int,
    crop_h: int,
    fill: Tuple[int, int, int] = (255, 255, 255),
) -> Image.Image:
    """从原图裁出 (0, crop_top) 起的 cell_w × crop_h 区域；越界部分铺 fill 色。"""
    w, h = source_rgb.size
    cell = Image.new("RGB", (cell_w, crop_h), fill)
    src_top = max(0, crop_top)
    src_bottom = min(h, crop_top + crop_h)
    if src_bottom > src_top:
        piece = source_rgb.crop((0, src_top, min(cell_w, w), src_bottom))
        try:
            with _flatten_to_rgb(piece) as rgb:
                cell.paste(rgb, (0, src_top - crop_top))
        finally:
            piece.close()
    return cell


def _render_candidate_sheet(
    source_rgb: Image.Image,
    window: Dict[str, Any],
    out_path: str,
    span: int = SEAM_PREVIEW_SPAN,
) -> str:
    """给一个切缝窗口的所有候选空白带生成接触表（每个候选裁切口上下各 span 像素，红线标切点）。"""
    candidates = window.get("candidates", [])
    if not candidates:
        return ""

    w, h = source_rgb.size
    label_h = SHEET_LABEL_HEIGHT
    gap = SHEET_GAP
    crop_h = span * 2
    # 宽图单列，常见手机长图（宽 ≤ 约 1280）双列，控制长图尺寸避免整体缩放后看不清字
    cols = 2 if len(candidates) > 1 and (w * 2 + gap * 3) <= 2600 else 1
    rows = (len(candidates) + cols - 1) // cols
    row_h = label_h + crop_h
    sheet_w = cols * w + (cols + 1) * gap
    sheet_h = rows * (row_h + gap) + gap
    canvas = Image.new("RGB", (sheet_w, sheet_h), (243, 243, 243))
    draw = ImageDraw.Draw(canvas)
    font = _load_draw_font(22)
    suggested = window.get("suggested")

    for i, cand in enumerate(candidates):
        row, col = divmod(i, cols)
        x0 = gap + col * (w + gap)
        y0 = gap + row * (row_h + gap)
        is_suggested = cand["id"] == suggested
        bar_color = (20, 20, 20) if is_suggested else (72, 72, 72)
        draw.rectangle([x0, y0, x0 + w - 1, y0 + label_h - 1], fill=bar_color)
        label = (
            f"SEAM {window['seam']}  CAND {cand['id']}  y={cand['y']}  "
            f"band={cand['y_top']}..{cand['y_bottom']} ({cand['height']}px)"
        )
        if is_suggested:
            label += "  [SUGGESTED]"
        draw.text((x0 + 8, y0 + 5), label, fill=(255, 255, 255), font=font)

        crop_top = cand["y"] - span
        cell = _paste_crop_with_margin(source_rgb, w, crop_top, crop_h)
        canvas.paste(cell, (x0, y0 + label_h))
        cell.close()
        cut_line_y = y0 + label_h + (cand["y"] - crop_top)
        draw.line([x0, cut_line_y, x0 + 60, cut_line_y], fill=(220, 0, 0), width=3)
        draw.line([x0 + w - 60, cut_line_y, x0 + w, cut_line_y], fill=(220, 0, 0), width=3)

    parent = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(parent, exist_ok=True)
    canvas.save(out_path)
    canvas.close()
    return out_path


def build_cut_plan(
    img_path: str,
    plan_path: Optional[str] = None,
    ratio: float = DEFAULT_RATIO,
    tolerance: int = DEFAULT_TOLERANCE,
    aspect_limit: float = DEFAULT_ASPECT_LIMIT,
    min_blank_height: int = DEFAULT_MIN_BLANK_HEIGHT,
    margin_ratio: float = DEFAULT_MARGIN_RATIO,
    tail_merge_ratio: float = DEFAULT_TAIL_MERGE_RATIO,
    cut_policy: str = DEFAULT_CUT_POLICY,
    max_pixels: Optional[int] = DEFAULT_MAX_PIXELS,
    prefix_cuts: Optional[List[int]] = None,
    overwrite: bool = False,
    boxes=None,
    protected_inputs=(),
) -> Dict[str, Any]:
    """只生成切点候选计划，不实际切片。

    按 prefix_cuts（已人工/视觉确定的前缀切点，可空）与当前 cut_policy 推演切片起点，
    逐窗口列出所有合格空白带候选（id / y / 上下界 / 高度），标出 suggested，并在
    plan_path 同目录写出每个窗口的候选接触表 `<stem>_w<seam>.png`。
    返回计划字典（可 JSON 序列化）。
    """
    if not all(map(math.isfinite, (ratio, tail_merge_ratio, aspect_limit))) or ratio <= 0:
        raise ValueError("ratio 必须大于 0")
    if tolerance < 0:
        raise ValueError("tolerance 不能为负数")
    if min_blank_height < 1:
        raise ValueError("min_blank_height 必须大于等于 1")
    if not (0.0 <= margin_ratio < 0.45):
        raise ValueError("margin_ratio 必须在 [0, 0.45) 范围内")
    if tail_merge_ratio < 0:
        raise ValueError("tail_merge_ratio 不能为负数")
    if cut_policy not in CUT_POLICIES:
        raise ValueError(f"cut_policy 只支持 {' / '.join(CUT_POLICIES)}")
    prefix = list(prefix_cuts or [])

    def write_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
        if plan_path:
            _preflight([img_path, *protected_inputs], [plan_path], overwrite)
            with _staged(plan_path, overwrite) as tmp:
                with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(plan, fh, ensure_ascii=False, indent=2)
                    fh.write("\n")
        return plan

    with _pillow_pixel_limit(max_pixels):
        img = _open_oriented(img_path, max_pixels)
        try:
            w, h = img.size
            if aspect_limit > 0 and (h / w) <= aspect_limit:
                if prefix:
                    raise ValueError("图片比例正常，无需切分，不能使用前缀切点")
                return write_plan(
                    {
                        "version": __version__,
                        "source": img_path,
                        "width": w,
                        "height": h,
                        "was_split": False,
                        "message": "图片比例正常，无需切分",
                        "cut_policy": cut_policy,
                        "prefix_cuts": [],
                        "windows": [],
                    }
                )

            bands = _scan_bands(img, margin_ratio, tolerance, min_blank_height)
            target_h = max(1, int(w * ratio))
            features = _cut_features(img, bands, target_h, boxes) if cut_policy == "smart" else None
            full_plan = _plan_slices(
                bands=bands,
                h=h,
                target_h=target_h,
                tail_merge_ratio=tail_merge_ratio,
                cut_policy=cut_policy,
                explicit_cuts=prefix or None,
                min_blank_height=min_blank_height,
                features=features,
            )
            prefix_count = len(prefix)
            if plan_path:
                sheets = [f"{os.path.splitext(plan_path)[0]}_w{i}.png"
                          for i, step in enumerate(full_plan, 1)
                          if step[2] == "blank" and i > prefix_count]
                _preflight([img_path, *protected_inputs], [plan_path, *sheets], overwrite)
            source_rgb = img

            try:
                windows: List[Dict[str, Any]] = []
                for idx, (y_start, y_end, cut_type, _overlap_top) in enumerate(full_plan, start=1):
                    if cut_type == "eof" or idx <= prefix_count:
                        continue
                    seam = idx
                    lo = y_start + int(target_h * 0.6)
                    hi = min(h - 1, y_start + target_h)
                    cands = _candidates_in_window(bands, y_start, target_h, h, min_blank_height)
                    if features:
                        cands = [c for c in cands if features[1](c.center)]
                    chosen: Optional[BlankBand] = None
                    if cut_type == "blank":
                        chosen = next((b for b in cands if b.center == y_end), None)

                    suggested_id: Optional[int] = None
                    candidates_payload = []
                    for cid, b in enumerate(cands, start=1):
                        if chosen is not None and b == chosen:
                            suggested_id = cid
                        candidates_payload.append(
                            {
                                "id": cid,
                                "y": b.center,
                                "y_top": b.y_top,
                                "y_bottom": b.y_bottom,
                                "height": b.height,
                            }
                        )
                    window: Dict[str, Any] = {
                        "seam": seam,
                        "slice_start": y_start,
                        "window_y": [lo, hi],
                        "target_y": min(h - 1, y_start + target_h),
                        "candidates": candidates_payload,
                        "suggested": suggested_id,
                        "suggested_y": y_end if cut_type == "blank" else None,
                        "auto_hard_cut": cut_type == "hard",
                    }
                    if cut_type == "hard":
                        window["auto_cut_y"] = y_end
                    elif plan_path:
                        base = os.path.splitext(plan_path)[0]
                        sheet_path = f"{base}_w{seam}.png"
                        with _staged(sheet_path, overwrite) as tmp:
                            _render_candidate_sheet(source_rgb, window, tmp)
                        window["contact_sheet"] = sheet_path
                    windows.append(window)
            finally:
                source_rgb.close()

            return write_plan(
                {
                    "version": __version__,
                    "source": img_path,
                    "width": w,
                    "height": h,
                    "was_split": True,
                    "ratio": ratio,
                    "target_h": target_h,
                    "tolerance": tolerance,
                    "min_blank_height": min_blank_height,
                    "margin_ratio": margin_ratio,
                    "tail_merge_ratio": tail_merge_ratio,
                    "cut_policy": cut_policy,
                    "prefix_cuts": prefix,
                    "total_seams": sum(1 for s in full_plan if s[2] != "eof"),
                    "seam_count": len(windows),
                    "windows": windows,
                }
            )
        finally:
            img.close()


def load_cuts_spec(cuts_arg: str) -> List[int]:
    """解析 --cuts 参数：JSON 文件路径或内联 JSON 字符串。

    支持三种写法：
    1. 整数数组：[992, 2307, 3479]
    2. 对象数组：[{"y": 992}, {"y": 2307}]
    3. plan 对象（含 windows 与 selections）：selections 为 [{"seam": 1, "id": 2}] 或
       [{"seam": 1, "y": 992}]，id 会按 windows 中的候选表解析为 y。
    返回按切缝顺序排列的 y 坐标列表（对应第 1、2、… 条切缝）。
    """
    if os.path.isfile(cuts_arg):
        with open(cuts_arg, "r", encoding="utf-8") as fh:
            raw = fh.read()
    else:
        raw = cuts_arg
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--cuts 需要 JSON 文件路径或 JSON 字符串，解析失败：{exc}")

    def parse_int_list(items: List[Any], what: str) -> List[int]:
        out: List[int] = []
        for i, item in enumerate(items, start=1):
            if isinstance(item, bool) or not isinstance(item, int):
                raise ValueError(f"{what} 第 {i} 项必须是整数 y 坐标，实际为 {item!r}")
            out.append(item)
        return out

    if isinstance(data, list):
        if all(isinstance(x, int) and not isinstance(x, bool) for x in data):
            return parse_int_list(data, "cuts")
        if all(isinstance(x, dict) and "y" in x for x in data):
            return parse_int_list([x["y"] for x in data], "cuts")
        raise ValueError("--cuts 数组必须是整数 y 列表，或每项含 y 字段的对象")

    if isinstance(data, dict):
        if "selections" in data:
            selections = data["selections"]
            if not isinstance(selections, list):
                raise ValueError("selections 必须是数组")
            windows = {
                w.get("seam"): w for w in data.get("windows", []) if isinstance(w, dict)
            }
            resolved: Dict[int, int] = {}
            for i, sel in enumerate(selections, start=1):
                if not isinstance(sel, dict) or "seam" not in sel:
                    raise ValueError(f"selections 第 {i} 项必须是含 seam 的对象")
                seam = sel["seam"]
                if isinstance(seam, bool) or not isinstance(seam, int):
                    raise ValueError(f"selections 第 {i} 项 seam 必须是整数")
                if "y" in sel:
                    y = sel["y"]
                    if isinstance(y, bool) or not isinstance(y, int):
                        raise ValueError(f"selections seam={seam} 的 y 必须是整数")
                    resolved[seam] = y
                elif "id" in sel:
                    window = windows.get(seam)
                    if window is None:
                        raise ValueError(f"selections seam={seam} 不在 plan 的 windows 中")
                    cand = next(
                        (c for c in window.get("candidates", []) if c.get("id") == sel["id"]),
                        None,
                    )
                    if cand is None:
                        raise ValueError(f"seam={seam} 没有候选 id={sel['id']}")
                    resolved[seam] = int(cand["y"])
                else:
                    raise ValueError(f"selections seam={seam} 必须提供 id 或 y")
            prefix = data.get("prefix_cuts") or []
            if not isinstance(prefix, list) or any(
                isinstance(v, bool) or not isinstance(v, int) for v in prefix
            ):
                raise ValueError("plan 的 prefix_cuts 必须是整数数组")
            if not resolved:
                return list(prefix)
            start = len(prefix) + 1
            nums = sorted(resolved)
            if nums != list(range(start, start + len(nums))):
                raise ValueError(
                    f"selections 的 seam 必须从 {start} 开始连续编号，实际为 {nums}"
                )
            return list(prefix) + [resolved[n] for n in nums]
        if isinstance(data.get("cuts"), list):
            return parse_int_list(data["cuts"], "cuts")
        raise ValueError(
            "plan 对象缺少 selections；请添加如 {\"selections\": [{\"seam\": 1, \"id\": 2}]}，"
            "或直接传入 y 坐标数组"
        )

    raise ValueError("--cuts 内容只能是整数数组、[{y: ...}] 或含 selections 的 plan 对象")


def render_seam_preview(
    result: SplitResult,
    out_path: str,
    span: int = SEAM_PREVIEW_SPAN,
    overwrite: bool = False,
    max_pixels: Optional[int] = DEFAULT_MAX_PIXELS,
) -> str:
    """导出切缝核验图：每条切缝上下各 span 像素放大，红线标切口（硬切重叠区另用蓝线标下片起点）。"""
    if len(result.slices) < 2:
        raise ValueError("切片不足 2 张，没有切缝可预览")
    if span < 1:
        raise ValueError("span 必须大于等于 1")

    label_h = SHEET_LABEL_HEIGHT
    gap = SHEET_GAP
    font = _load_draw_font(22)

    _preflight([result.source, *result.paths], [out_path], overwrite)
    with _pillow_pixel_limit(max_pixels):
        source_rgb = _open_oriented(result.source, max_pixels)

    try:
        w = source_rgb.width
        cells: List[Tuple[int, int, int, int, str, Tuple[int, int, int]]] = []
        # (crop_top, crop_h, above_end, below_start, label, bar_color)
        for i in range(len(result.slices) - 1):
            above = result.slices[i]
            below = result.slices[i + 1]
            overlap = max(0, below.overlap_top)
            above_end = above.y_end
            below_start = below.y_start
            if overlap > 0:
                crop_top = below_start - span
                crop_h = span * 2 + overlap
                label = (
                    f"HARD SEAM {i + 1}  above_end={above_end}  below_start={below_start}  "
                    f"overlap={overlap}px  [red=above end, blue=below start]"
                )
                bar_color = (96, 24, 24)
            else:
                crop_top = above_end - span
                crop_h = span * 2
                label = f"SEAM {i + 1}  y={above_end}  {above.cut_type} cut"
                bar_color = (20, 20, 20)
            cells.append((crop_top, crop_h, above_end, below_start, label, bar_color))

        sheet_h = gap
        for _, crop_h, *_ in cells:
            sheet_h += label_h + crop_h + gap
        if max_pixels and w * sheet_h > max_pixels:
            raise ValueError("预览图超过像素预算，请省略 --seam-preview")
        canvas = Image.new("RGB", (w, sheet_h), (243, 243, 243))
        draw = ImageDraw.Draw(canvas)
        y0 = gap
        for crop_top, crop_h, above_end, below_start, label, bar_color in cells:
            draw.rectangle([0, y0, w - 1, y0 + label_h - 1], fill=bar_color)
            draw.text((12, y0 + 5), label, fill=(255, 255, 255), font=font)
            cell = _paste_crop_with_margin(source_rgb, w, crop_top, crop_h)
            canvas.paste(cell, (0, y0 + label_h))
            cell.close()
            red_y = y0 + label_h + (above_end - crop_top)
            draw.line([0, red_y, 60, red_y], fill=(220, 0, 0), width=3)
            draw.line([w - 60, red_y, w, red_y], fill=(220, 0, 0), width=3)
            if below_start != above_end:
                blue_y = y0 + label_h + (below_start - crop_top)
                draw.line([0, blue_y, 60, blue_y], fill=(0, 90, 220), width=3)
                draw.line([w - 60, blue_y, w, blue_y], fill=(0, 90, 220), width=3)
            y0 += label_h + crop_h + gap

        parent = os.path.dirname(os.path.abspath(out_path))
        os.makedirs(parent, exist_ok=True)
        with _staged(out_path, overwrite) as tmp:
            canvas.save(tmp, format="PNG")
        canvas.close()
    finally:
        source_rgb.close()
    return out_path


def _validate_destinations(inputs, paths, extras, overwrite, clean, out_dir, preview):
    if preview and len(paths) < 2:
        raise ValueError("切片不足 2 张，没有切缝可预览")
    stale = []
    if clean and os.path.isdir(out_dir):
        current = {os.path.normcase(os.path.abspath(path)) for path in paths}
        for name in os.listdir(out_dir):
            path = os.path.join(out_dir, name)
            if (_SLICE_FILE_RE.fullmatch(name) and os.path.isfile(path)
                    and os.path.normcase(os.path.abspath(path)) not in current):
                stale.append(path)
    _preflight(inputs, [*paths, *extras], overwrite, stale)
    return stale


def smart_split_with_info(
    img_path: str,
    out_dir: str = "slices",
    ratio: float = DEFAULT_RATIO,
    tolerance: int = DEFAULT_TOLERANCE,
    fmt: Optional[str] = None,
    quiet: bool = False,
    aspect_limit: float = DEFAULT_ASPECT_LIMIT,
    min_blank_height: int = DEFAULT_MIN_BLANK_HEIGHT,
    margin_ratio: float = DEFAULT_MARGIN_RATIO,
    tail_merge_ratio: float = DEFAULT_TAIL_MERGE_RATIO,
    quality: int = DEFAULT_JPEG_QUALITY,
    clean: bool = False,
    max_pixels: Optional[int] = DEFAULT_MAX_PIXELS,
    cut_policy: str = DEFAULT_CUT_POLICY,
    explicit_cuts: Optional[List[int]] = None,
    overwrite: bool = False,
    boxes=None,
    protected_inputs=(),
    extra_outputs=(),
    preview_requested=False,
) -> SplitResult:
    """把长图按“优先连续空白带中点、其次硬切留重叠”的策略切片，并返回结构化元数据。

    参数
    ----
    img_path         : 输入图片路径。
    out_dir          : 切片输出目录（宽高比正常时不会创建）。
    ratio            : 目标切片高度 / 图片宽度，默认 1.5。
    tolerance        : 判定空白带的亮度极差阈值，默认 12。
    fmt              : 切片格式 "png" / "jpg"；默认跟随源文件，源为 jpg/jpeg 时用 jpg，否则 png。
    quiet            : 为 True 时不打印进度信息。
    aspect_limit     : 触发切分的高宽比阈值，默认 2.2；<= 0 表示强制切分。
    min_blank_height : 空白带最小连续高度（像素），默认 6。
    margin_ratio     : 空白行判定时忽略左右各占宽度的比例，默认 0.03（范围 [0, 0.45)）。
    tail_merge_ratio : 末尾残片小于目标片高该比例时并入上一片，默认 0.2（0 表示禁用）。
    quality          : 保存为 jpg 时的压缩质量（1-100），默认 92。
    clean            : 成功输出后清理不再需要的旧切片。
    overwrite        : 允许覆盖已有输出，始终保护输入。
    boxes            : smart 策略可参考的原图文字框列表。
    max_pixels       : Pillow 像素上限；默认 5 亿，传 0 表示不限制，传 None 保持全局设置。
    cut_policy       : 窗口内有多条候选空白带时的选择策略："default"（最靠下，原有行为）/
                       "widest"（最宽）/ "mid"（中点最接近目标片高），默认 "default"。
    explicit_cuts    : 可选，按顺序指定第 1、2、… 条切缝的绝对 y（必须落在当前窗口的合格
                       空白带内，否则抛 ValueError）；指定完后其余切缝继续按 cut_policy 规划。

    返回
    ----
    SplitResult 对象，包含原图尺寸、是否切分以及每张切片的路径与切点元数据。
    """
    if not all(map(math.isfinite, (ratio, tail_merge_ratio, aspect_limit))) or ratio <= 0:
        raise ValueError("ratio 必须大于 0")
    if tolerance < 0:
        raise ValueError("tolerance 不能为负数")
    if min_blank_height < 1:
        raise ValueError("min_blank_height 必须大于等于 1")
    if not (0.0 <= margin_ratio < 0.45):
        raise ValueError("margin_ratio 必须在 [0, 0.45) 范围内")
    if tail_merge_ratio < 0:
        raise ValueError("tail_merge_ratio 不能为负数")
    if not (1 <= quality <= 100):
        raise ValueError("quality 必须在 1 到 100 之间")
    if cut_policy not in CUT_POLICIES:
        raise ValueError(f"cut_policy 只支持 {' / '.join(CUT_POLICIES)}")

    if fmt is None:
        ext = os.path.splitext(img_path)[1].lower()
        fmt = "jpg" if ext in (".jpg", ".jpeg") else "png"
    fmt = fmt.lower().lstrip(".")
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt not in ("png", "jpg"):
        raise ValueError("fmt 只支持 png / jpg")

    with _pillow_pixel_limit(max_pixels):
        img = _open_oriented(img_path, max_pixels)
        try:
            w, h = img.size

            # 宽高比正常则无需切图
            if aspect_limit > 0 and (h / w) <= aspect_limit:
                if explicit_cuts:
                    raise ValueError("原图比例无需切分，使用 --cuts 时请同时指定 --force")
                _validate_destinations([img_path, *protected_inputs], [], extra_outputs,
                                       overwrite, False, out_dir, preview_requested)
                if not quiet:
                    print("图片比例正常，无需切分")
                return SplitResult(
                    source=img_path,
                    width=w,
                    height=h,
                    was_split=False,
                    slices=[
                        SliceInfo(
                            index=1,
                            path=img_path,
                            y_start=0,
                            y_end=h,
                            width=w,
                            height=h,
                            cut_type="original",
                            overlap_top=0,
                        )
                    ],
                    cut_policy=cut_policy,
                )

            bands = _scan_bands(img, margin_ratio, tolerance, min_blank_height)
            target_h = max(1, int(w * ratio))
            plan = _plan_slices(
                bands=bands,
                h=h,
                target_h=target_h,
                tail_merge_ratio=tail_merge_ratio,
                cut_policy=cut_policy,
                explicit_cuts=explicit_cuts,
                min_blank_height=min_blank_height,
                features=_cut_features(img, bands, target_h, boxes) if cut_policy == "smart" else None,
            )

            digits = max(2, len(str(len(plan))))
            paths = [os.path.join(out_dir, f"slice_{idx:0{digits}d}.{fmt}")
                     for idx in range(1, len(plan) + 1)]
            stale = _validate_destinations([img_path, *protected_inputs], paths, extra_outputs,
                                           overwrite, clean, out_dir, preview_requested)
            slice_infos: List[SliceInfo] = []

            for idx, (y_start, y_end, cut_type, overlap_top) in enumerate(plan, start=1):
                out_path = paths[idx - 1]
                with img.crop((0, y_start, w, y_end)) as part, _staged(out_path, overwrite) as tmp:
                    if fmt == "jpg":
                        with _flatten_to_rgb(part) as rgb_part:
                            rgb_part.save(tmp, format="JPEG", quality=quality, subsampling=0)
                    elif part.mode in ("CMYK", "YCbCr", "F", "PA"):
                        with part.convert("RGB") as rgb_part:
                            rgb_part.save(tmp)
                    else:
                        part.save(tmp)

                slice_infos.append(
                    SliceInfo(
                        index=idx,
                        path=out_path,
                        y_start=y_start,
                        y_end=y_end,
                        width=w,
                        height=y_end - y_start,
                        cut_type=cut_type,
                        overlap_top=overlap_top,
                    )
                )

            for old in stale:
                os.unlink(old)
            result = SplitResult(
                source=img_path,
                width=w,
                height=h,
                was_split=True,
                slices=slice_infos,
                cut_policy=cut_policy,
            )
            if not quiet:
                hard_cnt = sum(1 for s in slice_infos if s.cut_type == "hard")
                extra = f"（含 {hard_cnt} 处硬切重叠）" if hard_cnt else ""
                print(f"已切分为 {len(slice_infos)} 张图{extra}，保存在 {out_dir}/")
            return result
        finally:
            img.close()


def smart_split_long_image(
    img_path: str,
    out_dir: str = "slices",
    ratio: float = DEFAULT_RATIO,
    tolerance: int = DEFAULT_TOLERANCE,
    fmt: Optional[str] = None,
    quiet: bool = False,
    aspect_limit: float = DEFAULT_ASPECT_LIMIT,
    min_blank_height: int = DEFAULT_MIN_BLANK_HEIGHT,
    margin_ratio: float = DEFAULT_MARGIN_RATIO,
    tail_merge_ratio: float = DEFAULT_TAIL_MERGE_RATIO,
    quality: int = DEFAULT_JPEG_QUALITY,
    clean: bool = False,
    max_pixels: Optional[int] = DEFAULT_MAX_PIXELS,
    cut_policy: str = DEFAULT_CUT_POLICY,
    explicit_cuts: Optional[List[int]] = None,
    overwrite: bool = False,
    boxes=None,
) -> List[str]:
    """把长图按“优先连续空白带中点、其次硬切留重叠”的策略切片。

    返回切片路径列表；图片宽高比正常（无需切分）时返回 [img_path]。
    详细参数说明见 smart_split_with_info。
    """
    result = smart_split_with_info(
        img_path=img_path,
        out_dir=out_dir,
        ratio=ratio,
        tolerance=tolerance,
        fmt=fmt,
        quiet=quiet,
        aspect_limit=aspect_limit,
        min_blank_height=min_blank_height,
        margin_ratio=margin_ratio,
        tail_merge_ratio=tail_merge_ratio,
        quality=quality,
        clean=clean,
        max_pixels=max_pixels,
        cut_policy=cut_policy,
        explicit_cuts=explicit_cuts,
        overwrite=overwrite,
        boxes=boxes,
    )
    return result.paths


def slices_to_pdf(
    slice_paths: List[str],
    pdf_path: str,
    page_width_pt: float = 595.0,
    max_pixels: Optional[int] = DEFAULT_MAX_PIXELS,
    overwrite: bool = False,
) -> str:
    """把若干张同宽切片拼成一个多页 PDF：一片一页，无白边，页宽固定、页高等比。

    page_width_pt 默认 595（≈ A4 的 21cm 宽）。
    """
    if not slice_paths:
        raise ValueError("slice_paths 不能为空")
    if not math.isfinite(page_width_pt) or page_width_pt <= 0:
        raise ValueError("page_width_pt 必须大于 0")

    _preflight(slice_paths, [pdf_path], overwrite)
    images: List[Image.Image] = []
    with _pillow_pixel_limit(max_pixels), _staged(pdf_path, overwrite) as tmp:
        try:
            width_px: Optional[int] = None
            pixels = 0
            append = False
            for index, p in enumerate(slice_paths):
                with _open_oriented(p, max_pixels) as opened:
                    rgb = _flatten_to_rgb(opened)

                if width_px is None:
                    width_px = rgb.width
                elif rgb.width != width_px:
                    rgb.close()
                    raise ValueError("所有切片必须等宽，才能用同一个分辨率导出 PDF")
                images.append(rgb)
                pixels += rgb.width * rgb.height
                if pixels >= PDF_BATCH_PIXELS or index == len(slice_paths) - 1:
                    images[0].save(tmp, "PDF", save_all=True, append=append, title=Path(pdf_path).stem,
                                   append_images=images[1:], resolution=width_px * 72.0 / page_width_pt)
                    for page in images:
                        page.close()
                    images.clear()
                    pixels = 0
                    append = True
            return pdf_path
        finally:
            for im in images:
                im.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="smart_split_long_image",
        allow_abbrev=False,
        description="把竖长图按空白带切成多张可读切片（可选再拼成多页 PDF）",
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
        help=f"空白带亮度极差阈值（默认 {DEFAULT_TOLERANCE}）",
    )
    p.add_argument(
        "--aspect-limit",
        type=float,
        default=DEFAULT_ASPECT_LIMIT,
        help=f"触发切分的高宽比阈值（默认 {DEFAULT_ASPECT_LIMIT}，设为 0 表示强制切分）",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="无视高宽比阈值强制切分（等价于 --aspect-limit 0）",
    )
    p.add_argument(
        "--min-blank",
        type=int,
        default=DEFAULT_MIN_BLANK_HEIGHT,
        help=f"空白带最小连续高度像素（默认 {DEFAULT_MIN_BLANK_HEIGHT}）",
    )
    p.add_argument(
        "--margin",
        type=float,
        default=DEFAULT_MARGIN_RATIO,
        help=f"判定空白行时忽略左右边缘的比例（默认 {DEFAULT_MARGIN_RATIO}）",
    )
    p.add_argument(
        "--tail-merge",
        type=float,
        default=DEFAULT_TAIL_MERGE_RATIO,
        help=f"末尾残片小于目标片高该比例时并入上一片（默认 {DEFAULT_TAIL_MERGE_RATIO}，0 为禁用）",
    )
    p.add_argument(
        "--format",
        dest="fmt",
        choices=["png", "jpg"],
        default=None,
        help="切片格式（默认跟随源图：jpg 源切 jpg，其余切 png）",
    )
    p.add_argument(
        "--quality",
        type=int,
        default=DEFAULT_JPEG_QUALITY,
        help=f"输出 jpg 时的画质 1-100（默认 {DEFAULT_JPEG_QUALITY}）",
    )
    p.add_argument(
        "--clean",
        action="store_true",
        help="切片成功后清理多余的旧切片，不授权覆盖",
    )
    p.add_argument(
        "--max-pixels",
        type=int,
        default=DEFAULT_MAX_PIXELS,
        help=f"允许的最大像素数（默认 {DEFAULT_MAX_PIXELS}，传 0 表示不限制）",
    )
    p.add_argument(
        "--cut-policy",
        choices=list(CUT_POLICIES),
        default=DEFAULT_CUT_POLICY,
        help=(
            "窗口内多条候选空白带的选择策略：default 最靠下（原有行为）/ widest 最宽 / "
            f"mid 最接近目标片高 / smart 多页评分（默认 {DEFAULT_CUT_POLICY}）"
        ),
    )
    p.add_argument(
        "--plan",
        metavar="PLAN_JSON",
        default=None,
        help="只生成切点候选计划（JSON + 每个窗口的候选接触表 <stem>_w<seam>.png），不实际切片",
    )
    p.add_argument(
        "--plan-after",
        metavar="CUTS",
        default=None,
        help=(
            "仅配合 --plan 使用：在已确定的前缀切点之后重新规划剩余窗口（格式同 --cuts）；"
            "视觉挑选切点偏离默认推演时用它刷新后续窗口"
        ),
    )
    p.add_argument(
        "--cuts",
        metavar="CUTS",
        default=None,
        help=(
            "按指定切点切片：JSON 文件路径或内联 JSON；可为 y 坐标数组（按第 1、2… 条切缝顺序），"
            "或带 selections 的 plan JSON（selections 项为 {seam, id} 或 {seam, y}）"
        ),
    )
    p.add_argument(
        "--seam-preview",
        metavar="PNG",
        default=None,
        help="切片后导出切缝核验图（每条切缝上下各 70px 放大，红线标切口）",
    )
    p.add_argument("--pdf", default=None, metavar="PDF", help="可选：把所有切片再拼成一个多页 PDF")
    p.add_argument("--overwrite", action="store_true", help="允许覆盖已有输出，输入始终受保护")
    p.add_argument("--boxes", help="smart 策略使用的原图文字框 lines.json")
    p.add_argument("--json", dest="as_json", action="store_true", help="以 JSON 格式输出切片路径与切点元数据")
    p.add_argument("-q", "--quiet", action="store_true", help="不打印进度")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.plan and args.cuts:
        parser.error("--plan 与 --cuts 不能同时使用（先 --plan 生成计划，挑选后再 --cuts 切片）")
    if args.plan_after and not args.plan:
        parser.error("--plan-after 只能与 --plan 一起使用")
    if args.plan and (args.pdf or args.seam_preview or args.clean):
        parser.error("--plan 只生成计划，不接受 PDF、预览或清理选项")
    if args.boxes and args.cut_policy != "smart":
        parser.error("--boxes 需要 --cut-policy smart")
    aspect_limit = 0.0 if args.force else args.aspect_limit
    quiet = args.quiet or args.as_json

    try:
        protected = [p for p in (args.cuts, args.plan_after, args.boxes) if p and os.path.isfile(p)]
        boxes = None
        if args.boxes:
            boxes = json.loads(Path(args.boxes).read_text(encoding="utf-8"))
            if not isinstance(boxes, list):
                raise ValueError("文字框文件应为 JSON 数组")
        if args.plan:
            prefix_cuts = load_cuts_spec(args.plan_after) if args.plan_after else None
            plan = build_cut_plan(
                args.input,
                plan_path=args.plan,
                ratio=args.ratio,
                tolerance=args.tolerance,
                aspect_limit=aspect_limit,
                min_blank_height=args.min_blank,
                margin_ratio=args.margin,
                tail_merge_ratio=args.tail_merge,
                cut_policy=args.cut_policy,
                max_pixels=args.max_pixels,
                prefix_cuts=prefix_cuts,
                overwrite=args.overwrite,
                protected_inputs=protected,
                boxes=boxes,
            )
            if args.as_json:
                print(json.dumps(plan, ensure_ascii=False, indent=2))
            elif not quiet:
                if plan.get("was_split"):
                    print(
                        f"已生成切点计划：{args.plan}"
                        f"（{plan.get('seam_count', 0)} 个切缝窗口，候选接触表在同目录 *_w*.png）"
                    )
                else:
                    print(plan.get("message", "图片比例正常，无需切分"))
            return 0

        explicit_cuts = load_cuts_spec(args.cuts) if args.cuts else None
        result = smart_split_with_info(
            args.input,
            out_dir=args.out_dir,
            ratio=args.ratio,
            tolerance=args.tolerance,
            fmt=args.fmt,
            quiet=quiet,
            aspect_limit=aspect_limit,
            min_blank_height=args.min_blank,
            margin_ratio=args.margin,
            tail_merge_ratio=args.tail_merge,
            quality=args.quality,
            clean=args.clean,
            max_pixels=args.max_pixels,
            cut_policy=args.cut_policy,
            explicit_cuts=explicit_cuts,
            overwrite=args.overwrite,
            boxes=boxes,
            protected_inputs=protected,
            extra_outputs=[p for p in (args.pdf, args.seam_preview) if p],
            preview_requested=bool(args.seam_preview),
        )
        pdf_out: Optional[str] = None
        if args.pdf:
            pdf_out = slices_to_pdf(result.paths, args.pdf, max_pixels=args.max_pixels, overwrite=args.overwrite)
            if not quiet:
                print(f"已导出 PDF：{pdf_out}（{len(result.slices)} 页）")
        preview_out: Optional[str] = None
        if args.seam_preview:
            preview_out = render_seam_preview(result, args.seam_preview, overwrite=args.overwrite,
                                              max_pixels=args.max_pixels)
            if not quiet:
                print(f"已导出切缝核验图：{preview_out}")

        if args.as_json:
            payload = result.to_dict()
            if pdf_out is not None:
                payload["pdf"] = pdf_out
            if preview_out is not None:
                payload["seam_preview"] = preview_out
            if args.cuts:
                payload["cuts_source"] = args.cuts
            print(json.dumps(payload, ensure_ascii=False, indent=2))
    except Image.DecompressionBombError as exc:
        print(f"出错：图片像素超过安全上限（{exc}）。如确认为可信长图，可加 --max-pixels 0 重试。", file=sys.stderr)
        return 1
    except (OSError, ValueError, OverflowError) as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1
    return 0


def _configure_output():
    """Windows 的管道默认可能采用本地代码页。保留用户显式指定的编码。"""
    if os.name == "nt" and not os.getenv("PYTHONIOENCODING"):
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure") and not stream.isatty():
                stream.reconfigure(encoding="utf-8")


if __name__ == "__main__":
    _configure_output()
    raise SystemExit(main())

# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""仅用原图坐标恢复行、候选列与对话侧别。保留原始 OCR 框供复查。"""
from bisect import bisect_right
from statistics import median
import re

TIME = re.compile(
    r"^(?:(?:今天|昨天|前天|星期[一二三四五六日天]|周[一二三四五六日天]|"
    r"(?:\d{4}[-/.年])?\d{1,2}[-/.月]\d{1,2}日?)\s*)?"
    r"(?:上午|下午|晚上|凌晨|中午|早上)?\s*(?:[01]?\d|2[0-3])[:：][0-5]\d(?:[:：][0-5]\d)?$"
)


def rows_of(lines):
    """同行要有足够的垂直交集，避免框中心轻微错位改变左右顺序。"""
    rows = []
    for line in sorted(lines, key=lambda item: (item.cy, item.left)):
        if rows:
            anchor = rows[-1][0]
            size = min(line.bottom - line.top, anchor.bottom - anchor.top)
            common = min(line.bottom, anchor.bottom) - max(line.top, anchor.top)
            if common >= size * .55 and abs(anchor.cy - line.cy) <= size * .55:
                rows[-1].append(line)
                continue
        rows.append([line])
    for row in rows:
        row.sort(key=lambda item: item.left)
    return rows


def _bounds(row):
    return min(l.top for l in row), max(l.bottom for l in row)


def _infer_block(rows, width):
    # 用重复对齐的左右端点推断列，缺列保留为空。至少三行提供证据。
    anchors = [row for row in rows if len(row) >= 2]
    if len(anchors) < 3:
        return None
    height = median(l.bottom - l.top for row in anchors for l in row)
    tol = max(4, min(width * .04, height * 1.2))
    starts = []
    for side in ("left", "right"):
        clusters = []
        points = sorted((getattr(line, side), i, j) for i, row in enumerate(anchors)
                        for j, line in enumerate(row))
        for x, i, j in points:
            if not clusters or x - clusters[-1][0][0] > tol:
                clusters.append([])
            clusters[-1].append((x, i, j))
        for group in clusters:
            if len({i for _, i, _ in group}) < max(2, len(anchors) * .6):
                continue
            left = min(anchors[i][j].left for _, i, j in group)
            if not any(abs(left - seen) <= tol for seen in starts):
                starts.append(left)
    starts.sort()
    if not 2 <= len(starts) <= 20:
        return None
    edges = []
    for left, right in zip(starts, starts[1:]):
        gaps = [(a.right, b.left) for row in anchors for a, b in zip(row, row[1:])
                if a.left < right - tol and a.left >= left - tol and abs(b.left - right) <= tol]
        if len(gaps) < 2 or median(b - a for a, b in gaps) < max(4, height * .5):
            return None
        edges.append(round(median((a + b) / 2 for a, b in gaps)))
    if edges != sorted(set(edges)):
        return None
    # 跨过推断分隔的文字框可能是小标题或合并单元格，不硬拆。
    if any(l.left + tol < edge < l.right - tol for row in rows for l in row for edge in edges):
        return None
    top, bottom = _bounds(rows[0])[0], _bounds(rows[-1])[1]
    cuts = [(_bounds(a)[1] + _bounds(b)[0]) // 2 for a, b in zip(rows, rows[1:])]
    return dict(top=top, bottom=bottom, x=[0, *edges, width], y=[top, *cuts, bottom],
                kind="inferred")


def infer_tables(lines, width, grids):
    """在非网格区寻找连续的对齐列，不把散落的两行文字当成表。"""
    inferred = []
    group = []
    for row in rows_of(lines) + [[]]:
        if row:
            top, bottom = _bounds(row)
            allowed = not any(g["top"] <= row[0].cy < g["bottom"] for g in grids)
            contiguous = not group or top - _bounds(group[-1])[1] <= 3 * max(
                bottom - top, group[-1][0].bottom - group[-1][0].top)
        if not row or not allowed or not contiguous:
            while group and len(group[-1]) < 2:
                group.pop()
            grid = _infer_block(group, width)
            if grid:
                inferred.append(grid)
            group = []
        if row and allowed and (group or len(row) >= 2):
            group.append(row)
    return inferred


def _prose(lines, width, join=False, barriers=()):
    output = []
    previous = None
    for row in rows_of(lines):
        text = " ".join(l.text for l in row)
        line = row[0]
        if join and previous and len(row) == 1:
            height = line.bottom - line.top
            gap = line.top - previous.bottom
            # 右边接近页边，下一行左对齐且行距、字号相近，才能视为自动折行。
            if (previous.right >= width * .87 and
                    abs(line.left - previous.left) < height * .65 and
                    -.25 * height <= gap <= .85 * height and
                    .8 <= (previous.bottom - previous.top) / height <= 1.25 and
                    not previous.text.endswith(tuple("。！？.!?：:；;")) and
                    not re.match(r"^(?:[-•*]|\d+[.、])", text) and
                    not any(previous.cy < y < line.cy for y in barriers)):
                space = " " if output[-1][-1].isascii() and text[0].isascii() else ""
                output[-1] += space + text
            else:
                output.append(text)
        else:
            output.append(text)
        previous = line if len(row) == 1 else None
    return output


def draft(lines, grids, width=0, join=False, barriers=()):
    """普通行按阅读顺序输出，规则或推断网格按行列输出制表符分隔的草稿。"""
    output = []
    pos = 0
    for grid in grids:
        start = pos
        while pos < len(lines) and lines[pos].cy < grid["top"]:
            pos += 1
        output.extend(_prose(lines[start:pos], width, join, barriers))
        xs, ys = grid["x"], grid["y"]
        cells = {}
        while pos < len(lines) and lines[pos].cy < grid["bottom"]:
            line = lines[pos]
            col = bisect_right(xs, (line.left + line.right) // 2, 1, len(xs) - 1) - 1
            row = bisect_right(ys, line.cy, 1, len(ys) - 1) - 1
            cells.setdefault((row, col), []).append(line)
            pos += 1
        for row in range(len(ys) - 1):
            output.append("\t".join(" ".join(_prose(cells.get((row, col), []), width))
                                    for col in range(len(xs) - 1)))
    output.extend(_prose(lines[pos:], width, join, barriers))
    return "\n".join(output) + "\n"


def _bubble(image, row):
    """沿文字上下外缘找气泡底色，白底等无法辨别的情况回到位置启发式。"""
    left, right = row[0].left, max(l.right for l in row)
    top, bottom = _bounds(row)
    width = image.width
    step = max(1, width // 300)
    for y in (top - 1, bottom, top + 1, bottom - 2):
        if not 0 <= y < image.height:
            continue
        bg = image.getpixel((0, y))
        def foreground(x):
            return max(abs(a - b) for a, b in zip(image.getpixel((x, y)), bg)) > 12
        x = (left + right) // 2
        if not foreground(x):
            continue
        a = b = x
        while a >= step and foreground(a - step):
            a -= step
        while b + step < width and foreground(b + step):
            b += step
        if a <= left + step and b >= right - step and b - a < width * .9:
            return a, b
    return left, right


def chat_draft(image, lines):
    """按时间和气泡位置生成候选对话。侧别不推断真实身份。"""
    messages, stamp = [], None
    output, check = [], []
    for row in rows_of(lines):
        top, bottom = _bounds(row)
        text = " ".join(l.text for l in row)
        left, right = _bubble(image, row)
        center = (left + right) / (2 * image.width)
        if TIME.fullmatch(text) and .32 <= center <= .68:
            stamp = text
            output.append(f"【时间】{stamp}")
            messages.append(dict(kind="time", text=stamp, top=top, bottom=bottom))
            continue
        side = "左" if center < .44 else "右" if center > .56 else "待核"
        if side == "待核":
            check.append((top, bottom))
        prev = messages[-1] if messages else {}
        if (prev.get("side") == side and side != "待核" and
                0 <= top - prev["bottom"] <= .5 * (bottom - top) and
                abs(prev["left"] - left) <= .05 * image.width):
            prev["text"] += "\n" + text
            prev["bottom"] = bottom
            prev["right"] = max(right, prev["right"])
            output[-1] += "\n  " + text
        else:
            messages.append(dict(kind="message", side=side, time=stamp, text=text,
                                 top=top, bottom=bottom, left=left, right=right))
            output.append(f"【{side}】{text}")
    return "\n".join(output) + "\n", messages, check

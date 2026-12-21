#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""离线端到端评测。使用真实 OCR，不记录原文和私人路径。"""
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from time import perf_counter
import argparse
import json
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import read_long_image as rd

TRIP = """01 周末出游
环湖一日行程
从北岸出发，沿湖走到西边的观景台。
全程 6 公里 步行约 2 小时
02 沿途停靠
当天安排
时间\t地点\t活动
09:00\t北岸码头\t集合出发
10:30\t芦苇栈道\t观察水鸟
12:00\t湖畔草坪\t野餐休息
15:30\t西侧观景台\t拍照返程
遇到大雨，改到湖边的自然馆集合。
03 出行清单
出发前的准备
穿一双防滑的鞋
木栈道靠近水面，雨后容易打滑。
带好饮用水
沿途只有北岸码头设有补水点。
预留返程时间
末班接驳车在下午五点发车。
示例行程，地点与时间均为虚构。"""


def generated(directory, font_path):
    """用指定的中文字体绘制无私人信息的测试输入。"""
    font = ImageFont.truetype(font_path, 34)
    chat = directory / "chat.png"
    rows = [("时间", "09:30"), ("左", "明天几点集合"), ("右", "上午十点"),
            ("左", "好的收到"), ("时间", "10:15"), ("右", "改到北门集合"), ("左", "好的收到")]
    with Image.new("RGB", (720, 1700), "#ededed") as image:
        draw = ImageDraw.Draw(image)
        for idx, (side, text) in enumerate(rows):
            y = idx * 220 + 90
            w = round(draw.textlength(text, font=font))
            x = {"左": 80, "右": 640 - w, "时间": (720 - w) // 2}[side]
            if side != "时间":
                draw.rounded_rectangle((x - 22, y - 16, x + w + 22, y + 62), radius=12,
                                       fill="white" if side == "左" else "#98e970")
            draw.text((x, y), text, font=font, fill="#191919")
        image.save(chat)
    yield "chat", chat, "chat", "\n".join(f"【{s}】{t}" for s, t in rows)
    table = directory / "table.png"
    rows = [["日期", "地点", "人数"], ["周一", "北岸", "12"], ["周二", "西湖", "18"],
            ["周三", "", "20"], ["周四", "南门", "15"], ["周五", "东门", "16"]]
    with Image.new("RGB", (720, 1660), "white") as image:
        draw = ImageDraw.Draw(image)
        for i, row in enumerate(rows):
            for x, text in zip((66, 300, 550), row):
                draw.text((x, 100 + 86 * i), text, font=font, fill="black")
        image.save(table)
    yield "borderless", table, "table", "\n".join("\t".join(row) for row in rows)


def compact(text):
    return "".join(text.split())


def metrics(expected, actual):
    """用字符计数差衡量缺失和多余，逐行对齐评估次序，表格按单元格位置核对。"""
    a, b = compact(expected), compact(actual)
    ref, got = Counter(a), Counter(b)
    exp = [compact(x) for x in expected.splitlines() if x.strip()]
    out = [compact(x) for x in actual.splitlines() if x.strip()]
    common = sum((Counter(exp) & Counter(out)).values())
    ordered = sum(m.size for m in SequenceMatcher(None, exp, out, autojunk=False).get_matching_blocks())
    duplicate = sum(max(0, n - exp.count(key)) for key, n in Counter(out).items() if key in exp)
    result = dict(expected_chars=len(a), missing_chars=sum((ref - got).values()),
                  extra_chars=sum((got - ref).values()), duplicate_rows=duplicate,
                  order_mismatch_rows=common - ordered, exact_text=a == b)
    cells = lambda text: [[compact(c) for c in row.split("\t")]
                          for row in text.splitlines() if "\t" in row]
    rows, actual_rows = cells(expected), cells(actual)
    if rows:
        result["expected_cells"] = sum(map(len, rows))
        result["matched_cells"] = sum(x == y for r, s in zip(rows, actual_rows) for x, y in zip(r, s))
        result["actual_cells"] = sum(map(len, actual_rows))
    return result


def evaluate(label, path, mode, expected):
    with tempfile.TemporaryDirectory() as temp:
        start = perf_counter()
        info = rd._read(path, Path(temp), mode, "standard")
        elapsed = perf_counter() - start
        if "draft" not in info:
            raise RuntimeError(f'{label} 无 OCR 草稿，{info.get("reason")}')
        actual = Path(info["draft"]).read_text(encoding="utf-8")
        return dict(case=label, seconds=round(elapsed, 3), mode=info["mode"],
                    version=info["ocr_version"], review_fraction=info["review_fraction"],
                    review_pixels=info["review_pixels"], low=info["low_confidence_count"],
                    **metrics(expected, actual))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", help="本机中文字体路径，额外测试模拟对话和无边框表格")
    parser.add_argument("--manifest", type=Path, help="自有脱敏样本的 JSON 清单")
    args = parser.parse_args()
    cases = [("lakeside", ROOT / "examples/lakeside.png", "auto", TRIP)]
    with tempfile.TemporaryDirectory() as temp:
        if args.font:
            cases.extend(generated(Path(temp), args.font))
        if args.manifest:
            folder = args.manifest.parent
            for i, item in enumerate(json.loads(args.manifest.read_text(encoding="utf-8"))):
                cases.append((f"private-{i}", folder / item["image"], item["mode"],
                              (folder / item["expected"]).read_text(encoding="utf-8")))
        for case in cases:
            print(json.dumps(evaluate(*case)))

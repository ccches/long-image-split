#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ccches
"""长图任务入口。阅读任务只准备证据，摘要、转录和确认由 Agent 完成。"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import io
import json
import sys
import tempfile

if __package__:
    from . import read_long_image as reader, smart_split_long_image as splitter
else:
    import read_long_image as reader
    import smart_split_long_image as splitter


TASKS = {
    "auto": ("auto", "standard"),
    "summarize": ("hybrid", "fast"),
    "transcribe": ("text", "strict"),
    "table": ("table", "strict"),
    "chat": ("chat", "strict"),
    "visual": ("visual", "standard"),
}


def main(argv=None):
    """将任务映射到兼容命令。PDF 单独导出时自动释放中间切片。"""
    parser = argparse.ArgumentParser(
        allow_abbrev=False, description=__doc__, usage="%(prog)s INPUT [--task TASK] [-o PATH] [选项]",
        epilog="切图可加 --ratio 1.2、--force、--seam-preview 等，见 smart_split_long_image.py --help。"
               "阅读可加 --brief 精简输出，见 read_long_image.py --help。")
    parser.add_argument("--task", choices=[*TASKS, "split", "pdf"], default="auto")
    parser.add_argument("-o", "--out-dir", help="阅读或切片目录，pdf 任务使用目标 PDF 路径")
    parser.add_argument("--pdf", help="随切片导出 PDF，也可用作 pdf 任务目标")
    parser.add_argument("--review-level", choices=("fast", "standard", "strict"))
    parser.add_argument("--cut-policy", choices=splitter.CUT_POLICIES)
    parser.add_argument("--version", action="version", version=splitter.__version__)
    args, extra = parser.parse_known_args(argv)
    if args.task in TASKS:
        if args.pdf or args.cut_policy or any(x.split("=")[0] == "--mode" for x in extra):
            parser.error("阅读任务请用 --task 选择模式，不接受切片参数")
        mode, level = TASKS[args.task]
        options = ["--mode", mode, "--review-level", args.review_level or level]
        if args.out_dir:
            options.extend(["-o", args.out_dir])
        return reader.main(options + extra)
    if args.review_level:
        parser.error("--review-level 仅适用于阅读任务")
    options = ["--cut-policy", args.cut_policy or "smart", "--json"]
    if args.task == "split":
        if args.out_dir:
            options.extend(["-o", args.out_dir])
        if args.pdf:
            options.extend(["--pdf", args.pdf])
        return splitter.main(options + extra)
    if not (args.out_dir or args.pdf) or (args.out_dir and args.pdf):
        parser.error("pdf 任务请用 -o 或 --pdf 指定一个目标 PDF 文件")
    if any(x.split("=")[0] in ("--plan", "--clean") for x in extra):
        parser.error("pdf 任务不接受 --plan 或 --clean")
    target = args.pdf or args.out_dir
    if not target.lower().endswith(".pdf"):
        parser.error("pdf 任务请指定以 .pdf 结尾的输出文件")
    with tempfile.TemporaryDirectory(prefix="long-pdf-") as tmp:
        stream = io.StringIO()
        with redirect_stdout(stream):
            status = splitter.main(options + ["-o", tmp, "--pdf", target] + extra)
        if status:
            return status
        result = json.loads(stream.getvalue())
        for page in result["slices"]:
            page.pop("path", None)
        result["page_count"] = result["slice_count"]
        print(json.dumps(result))
    return 0


if __name__ == "__main__":
    splitter._configure_output()
    raise SystemExit(main())

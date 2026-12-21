# 命令行与 Python API

[返回首页](../README.md) · [按章节选切口](../references/visual-cut-selection.md)

从仓库根目录运行以下命令。含空格的路径需要加引号。

## 阅读长图

```bash
python scripts/read_long_image.py examples/lakeside.png
python scripts/read_long_image.py examples/demo_long.png --mode visual -o output/visual
python scripts/read_long_image.py --help
```

`read_long_image.py` 输出 JSON。请按返回的 `mode` 处理，自动判断和 OCR 回退都可能改变实际模式。输出目录必须是新路径，未指定时用系统临时目录。原图保持不变。

| 字段 | 含义 |
| --- | --- |
| `source`、`width`、`height` | 原图路径及按 EXIF 方向摆正后的尺寸 |
| `directory` | 本次工作目录 |
| `draft`、`boxes` | UTF-8 草稿文件和逐框 JSON 文件，包含文字、置信度及左上、右下坐标 |
| `line_count`、`low_confidence_count` | 识别框数和置信度低于 0.80 的框数。框数与表格行数不同 |
| `grids` | 候选表格在原图上的横纵边界。可能为空 |
| `review` | 需要核对的图片及纵坐标范围。长区域可能分成多张，按坐标去重 |
| `slices`、`reason` | 视觉模式返回的图片和选择该模式的原因，此时没有文字草稿 |

文字和表格模式使用可选的 `rapidocr-onnxruntime`。本地验证过 1.2.3，其他环境请根据 Python 版本和平台选择兼容的安装包。识别前会摆正方向并将透明背景铺白。超长图分段送入引擎，根据原图位置合并重叠框，保留不同位置的相同文本。草稿按可见分隔线估计行列，密排、复杂底纹、无边框或合并单元格可能导致错列。核对金额等关键数据时应查看原图。

## 切片与 PDF

```bash
python scripts/smart_split_long_image.py examples/demo_long.png -o output/demo --json
python scripts/smart_split_long_image.py examples/lakeside.png -o output/pages --cut-policy widest --pdf output/pages.pdf --seam-preview output/seams.png --json
python scripts/smart_split_long_image.py --help
```

第一个命令对应 [六色区块原图](../examples/demo_long.png)，输出 [第 1 张](../examples/slices/slice_01.png)、[第 2 张](../examples/slices/slice_02.png) 和 [第 3 张](../examples/slices/slice_03.png)。三张的高度分别为 568、642、580 像素。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-o`、`--out-dir` | `slices` | 允许复用目录，同名切片会被覆盖 |
| `--ratio` | 1.5 | 目标片高除以图片宽度 |
| `--aspect-limit` | 2.2 | 高宽比超过阈值才切分，`--force` 可跳过判断 |
| `--cut-policy` | `default` | 默认取窗口内最靠下的空白带。另可选 `widest` 或 `mid` |
| `--min-blank` | 6 | 连续空白带的最小高度，单位为像素 |
| `--tolerance` | 12 | 空白带的亮度极差上限。底纹明显时可试 16 至 24 |
| `--margin` | 0.03 | 检测空白时左右各忽略的宽度比例 |
| `--tail-merge` | 0.2 | 允许末片额外容纳的目标片高比例，设为 0 禁用 |
| `--format`、`--quality` | 随源图、92 | JPEG 源图默认输出 JPEG，其他默认 PNG。质量只影响 JPEG |
| `--max-pixels` | 500000000 | 调整 Pillow 的像素保护阈值。传 0 关闭保护，仅限可信输入且内存充足时使用 |
| `--pdf` | 关闭 | 将等宽切片导出成页宽 595 pt、页高等比的 PDF |
| `--seam-preview` | 关闭 | 为两片及以上的结果生成切缝核验图 |
| `--json`、`-q` | 关闭 | 分别用于输出结构化结果或关闭进度提示 |

**输出保护**　`--clean` 会在写入前删除指定目录中名称为 `slice_数字.png`、`.jpg` 或 `.jpeg` 的旧切片。只在确认这些文件均可删除时使用，避免把原图目录当成切片目录。

### 看懂切片坐标

JSON 的 `slices` 按阅读顺序排列。每片范围为 `[y_start, y_end)`，即含起点、不含终点。`cut_type` 为 `original` 表示返回原图，`blank` 表示在空白处切开，`hard` 表示硬切，`eof` 表示最后一片。硬切后查看下一张的 `overlap_top`，该区域已经出现在上一张底部。

目标高度取宽度乘 `ratio` 后的整数，最小为 1。脚本扫描整张图，在目标片高的 60% 到 100% 之间查找相交的空白带。没有候选时按目标高度切开，下一片回退目标片高的五分之一，最多 80 像素。需要自选切口时参阅 [候选计划、前缀刷新和指定切点](../references/visual-cut-selection.md)。

## Python API

从仓库根目录导入切片模块，或将该单文件脚本放入 Python 模块搜索路径后直接导入。

```python
from scripts.smart_split_long_image import (
    build_cut_plan, render_seam_preview, smart_split_long_image,
    smart_split_with_info, slices_to_pdf,
)

source = "examples/lakeside.png"
result = smart_split_with_info(
    source, out_dir="output/api", cut_policy="widest", quiet=True
)
print(result.to_dict())
slices_to_pdf(result.paths, "output/api.pdf")
if len(result.paths) > 1:
    render_seam_preview(result, "output/api-seams.png")

# 只需路径列表时可以用简化接口。
paths = smart_split_long_image("examples/demo_long.png", out_dir="output/blocks")

# 先生成候选计划，选择第一处建议切点，后续由脚本自动处理。
plan = build_cut_plan(source, plan_path="output/plan.json", cut_policy="widest")
first = plan["windows"][0]["suggested_y"]
if first is not None:
    chosen = smart_split_with_info(
        source, out_dir="output/chosen", explicit_cuts=[first], cut_policy="widest"
    )
    print(chosen.paths)
```

## 排查问题

- 原图比例正常而字很密时，试用 `--force --ratio 1.2`。即使强制处理，图片短于目标片高时也可能只有一片。
- 有侧边栏时可调整 `--margin`。水印和表格竖线可能让整段没有空白带，硬切处需要检查重叠。
- 几何算法无法判断语义。浅色卡片内部的留白也可能被识别成边界，要求章节完整时请看候选图。
- 输出中没有 `draft` 时，先看 `mode` 和 `reason`。若属于布局判断，可用 `--mode text` 重试。若本地 OCR 未安装，请在执行脚本的同一个 Python 环境安装 `requirements-ocr.txt`。

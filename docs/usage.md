# 命令行与 Python API

[返回首页](../README.md) · [按章节选切口](../references/visual-cut-selection.md)

从仓库根目录运行以下命令。含空格的路径需要加引号。

## 阅读长图

首选统一入口。旧的两个命令和 Python 函数仍可直接使用。

```bash
python scripts/long_image.py examples/lakeside.png --task summarize --brief
python scripts/long_image.py examples/lakeside.png --task transcribe -o output/text
python scripts/long_image.py examples/lakeside.png --task table -o output/table
python scripts/long_image.py examples/lakeside.png --task pdf -o output/only.pdf
python scripts/long_image.py examples/lakeside.png --task split -o output/pieces --boxes output/text/lines.json
```

`summarize` 使用 `hybrid` 和 `fast`，只准备阅读材料。大块连续图形或密集内容交给 Agent 看核验图，原坐标保留在 `visual_regions`。准确全文请用 `transcribe`，它会识别整图、保留物理行并提供全幅核验。对话用 `--task chat`，逐片看图用 `--task visual`。真实处理方式以索引的 `mode` 为准。

可用 `--review-level fast|standard|strict` 显式选择核验量。三档均保留疑似漏行、识别冲突、表格、关键格式和图形区。fast 保留分数低于 0.65 的文字图，standard 将阈值提高到 0.80，低分框占比超过 35% 时整图核验。strict 或显式 table 始终提供整图核验。视觉回退直接提供完整原图或全套切片。核验范围不能证明 OCR 文字准确。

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
| `index`、`requested_mode`、`review_level` | 持久化索引路径、请求模式和核验级别。`--brief` 只在标准输出中用计数代替长数组 |
| `visual_regions`、`overview` | 混合模式交给视觉核验的原图区域、视觉切片模式的全局缩略图 |
| `checks`、`messages` | 可选核验清单和对话 JSON。框号与表格行列号从 1 开始，时间关联到后续候选消息 |
| `review_fraction`、`review_pixels` | 去重的纵向覆盖比例、含重叠的实际核验图像素总量 |
| `ocr_version`、`score_calibration` | 实际引擎版本和校准方式。框内 `score` 为原始分数，`calibrated_score` 用于复核判断 |

RapidOCR 1.2.3 在计算平均分时会多计一个近零值。对该版本按未去空格的识别长度 n 将分数乘以 (n+1)/n 并截到 1，其他版本沿用原始值。分数仅用于筛选。无边框表格至少需要 3 行提供列对齐证据，`kind=inferred` 的网格和聊天侧别均为推断。居中的聊天项或归属不明时标为待核。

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
| `-o`、`--out-dir` | `slices` | 可复用目录，同名文件默认拒绝覆盖。统一入口 pdf 任务的 -o 为 PDF 路径 |
| `--ratio` | 1.5 | 目标片高除以图片宽度 |
| `--aspect-limit` | 2.2 | 高宽比超过阈值才切分，`--force` 可跳过判断 |
| `--cut-policy` | 原脚本 `default`，统一入口 `smart` | 传统模式取最靠下、最宽或最接近目标的空白带。smart 综合多页方案 |
| `--boxes` | 无 | smart 可传同一原图的 UTF-8 文字框 JSON。贯穿切口的框受保护，无可行切口时仍可能硬切 |
| `--overwrite` | 关闭 | 显式允许替换输出文件，仍拒绝输入冲突和多个输出写到同一位置 |
| `--min-blank` | 6 | 连续空白带的最小高度，单位为像素 |
| `--tolerance` | 12 | 空白带的亮度极差上限。底纹明显时可试 16 至 24 |
| `--margin` | 0.03 | 检测空白时左右各忽略的宽度比例 |
| `--tail-merge` | 0.2 | 允许末片额外容纳的目标片高比例，设为 0 禁用 |
| `--format`、`--quality` | 随源图、92 | JPEG 源图默认输出 JPEG，其他默认 PNG。质量只影响 JPEG |
| `--max-pixels` | 500000000 | 调整 Pillow 的像素保护阈值。传 0 关闭保护，仅限可信输入且内存充足时使用 |
| `--pdf` | 关闭 | 将等宽切片导出成页宽 595 pt、页高等比的 PDF |
| `--seam-preview` | 关闭 | 为两片及以上的结果生成切缝核验图 |
| `--json`、`-q` | 关闭 | 分别用于输出结构化结果或关闭进度提示 |

**输出保护**　`--clean` 在本次切片成功后清理不再使用的 `slice_数字.png`、`.jpg` 或 `.jpeg` 文件。只在确认这些文件均可删除时使用。覆盖同名文件另需 `--overwrite`。命令在写入前检查所有目标路径，逐文件临时写入并发布。磁盘故障时先前成功的文件可能保留。

**长图预算**　像素上限按输入宽高乘积检查。切片器按条带计算空白带，smart 在每一层保留最多 32 个起点，比较空白高度、目标距离、边缘底色、标题间距、硬切和尾片。PDF 分批编码，单批累计达到 1600 万像素后写出。Pillow 仍需要解码整张原图，大图请按可用内存降低 `--max-pixels`。超大核验图建议先分段处理。

### 看懂切片坐标

整张网格表比页面更长时，smart 尝试把硬切位置移到只有细竖线的行间，并保留重叠。若没有可靠行间或可行的文字框间隙，会按目标高度硬切。分页后对照原图核对表头和跨页行。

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

## 离线评测

基础测试只用 Pillow。安装可选依赖后可用以下命令进行真实引擎评测。Windows 示例使用本机已有的中文字体，其他系统可提供任意可用的中文字体文件。

```bash
python tests/benchmark_ocr.py
python tests/benchmark_ocr.py --font C:/Windows/Fonts/msyh.ttc
python tests/benchmark_ocr.py --manifest private/cases.json
```

首条核对行程图。第二条额外在临时目录生成模拟对话和带空格的无边框表。第三条附加自有脱敏样本。清单示例为 `[{"image":"sample.png","mode":"table","expected":"truth.tsv"}]`，路径相对清单目录。对照文本使用 UTF-8，表格以制表符分列。不要把个人原图、草稿或清单提交到仓库。

输出逐例给出秒数、原图核验覆盖率、核验像素数和准确性。字符缺失与多余按去空白后的字符频数差计算，不能区分替换与独立增删。行序用相同行与有序匹配行的差估算。单元格按位置逐项比较。对话基准使用常规核验以便比较，统一入口默认严格核验。真实引擎回归测试可设置环境变量 `LONG_IMAGE_TEST_OCR=1` 后执行完整单元测试。

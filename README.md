# long-image-split

把一张竖向长截图切成便于阅读的小图，或导出一页一张的 PDF。也可以用本地 OCR 提取文字和表格，保留需要核对的原图区域。

支持 **Python 命令行** 和 **Agent Skill**。切片与 PDF 只需 Pillow，文字识别按需安装。脚本在本机处理图片，无需 API 密钥。

[快速开始](#快速开始) · [作为技能使用](#作为技能使用) · [提取文字和表格](#提取文字和表格) · [切片与分页](#切片与分页) · [命令行与 Python API](docs/usage.md)

![一张环湖行程长图沿两处空白分成三张，插画、行程表和清单各占一张](examples/preview.png)

[查看示例原图](examples/lakeside.png) · 720 × 2370 像素 · 示例中的行程和地点均为虚构。

## 快速开始

从源码目录运行，使用 Python 3.8+。仅切片、看图、导出 PDF 时安装基础依赖即可。

```bash
python -m pip install -r requirements.txt
python scripts/long_image.py examples/lakeside.png --task split -o output/trip --pdf output/trip.pdf
```

示例图分为三张，切口在原图第 765 和 1564 像素，行程表完整保留在第二页。只导出 PDF 可用 `--task pdf -o output/trip-only.pdf`。此时中间切片自动清理。PDF 每页一张图片，无可搜索文字层。

**使用新路径。** 输出文件已存在时默认停止。只在明确允许替换旧输出时加 `--overwrite`。输入图片、计划输入和文字框输入始终受保护。`--clean` 会在成功切片后移除输出目录中多余的旧切片，日常使用无需开启。阅读任务只接受新目录。

## 作为技能使用

下载精简包 `long-image-split.zip` 并解压，保留包含 `SKILL.md`、`scripts/`、`references/` 和两份依赖清单的整个目录。Codex 可放在 `~/.agents/skills/long-image-split/`，WorkBuddy 可放在 `~/.workbuddy/skills/long-image-split/`。用客户端实际调用的 Python 安装依赖。源码包 `long-image-split-github.zip` 额外包含示例、文档和测试。

附上原图后，可以试试这些说法。

> 总结这张长截图，保留插图里的关键结论。

> 按说话顺序还原聊天记录，把最后敲定的时间和地点标出来。

> 把这张账单转成表格，逐行核对金额，看不清的地方标出来。

> 按章节分成多页 PDF，尽量把标题和正文放在一起。

## 提取文字和表格

需要文字草稿时，在同一个 Python 环境中安装可选依赖。

```bash
python -m pip install -r requirements-ocr.txt
python scripts/long_image.py examples/lakeside.png --task table -o output/reading
```

阅读结果在 `output/reading/index.json`。配备本地 RapidOCR 后，打开 `draft.txt` 查看以制表符分列的草稿，使用 `check_*.png` 核对。示例里的行程如下。

| 时间 | 地点 | 活动 |
| --- | --- | --- |
| 09:00 | 北岸码头 | 集合出发 |
| 10:30 | 芦苇栈道 | 观察水鸟 |
| 12:00 | 湖畔草坪 | 野餐休息 |
| 15:30 | 西侧观景台 | 拍照返程 |

### 选择阅读方式

| `--task` | 用途 | 默认核验 |
| --- | --- | --- |
| `auto` | 自动判断文字、表格、混合或视觉阅读 | standard |
| `summarize` | 准备摘要素材，插图与密集区域单独看图 | fast |
| `transcribe` | 全文 OCR，原图逐片核对 | strict |
| `table` | 有线网格、对齐的无边框表、空单元格 | 整图 |
| `chat` | 聊天侧别、居中时间和候选消息 | strict |
| `visual` | 全局缩略图和顺序切片，不加载 OCR | 全部切片 |

脚本负责准备证据。Agent 按 `mode` 读取原图与草稿并生成最终答案。OCR 不可用或超过 4000 万像素时，索引给出回退原因和视觉材料。对话侧别、推断列、自动折行和识别分数都可能有误。核对人名、金额和日期时查看原图。

## 切片与分页

统一入口默认 `smart`，在多个页面间选择留白，兼顾标题、卡片边界、末页大小和硬切次数。已有同一原图的完整文字框时，加 `--boxes output/reading/lines.json` 保护跨行文字。几何判断不能保证语义完整，卡片或章节有明确要求时请[看图选切口](references/visual-cut-selection.md)。

| 目标 | 可选参数 |
| --- | --- |
| 优先宽留白 | `--cut-policy widest` |
| 片高接近 | `--cut-policy mid` |
| 密表格 | `--ratio 1.2 --format png` |
| 较短图片尝试分页 | `--force` |
| 检查切缝 | `--seam-preview output/seams.png` |

高宽比不超过 2.2 时默认保留原图，PDF 可导出为单页。找不到安全留白时硬切，下一片最多回退 80 像素。按 `overlap_top` 与原图位置去重。

## 开发与许可

```bash
python -m unittest discover -s tests -v
python tests/benchmark_ocr.py
```

基础测试仅需 Pillow。第二条需安装可选 OCR，衡量识别字符、重复行、行序、表格单元格、核验量和耗时。[评测说明](docs/usage.md#离线评测)列出了模拟对话、无边框表格和自有脱敏图片的测试方法。

[使用手册](docs/usage.md) · [贡献指南](CONTRIBUTING.md) · [更新日志](CHANGELOG.md) · [MIT 许可证](LICENSE) © 2026 ccches

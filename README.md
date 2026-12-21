# long-image-split

把一张竖向长截图切成便于阅读的小图，或导出一页一张的 PDF。也可以用本地 OCR 提取文字和表格，保留需要核对的原图区域。

支持 **Python 命令行** 和 **Agent Skill**。切片与 PDF 只需 Pillow，文字识别按需安装。脚本在本机处理图片，无需 API 密钥。

[快速开始](#快速开始) · [作为技能使用](#作为技能使用) · [提取文字和表格](#提取文字和表格) · [切片与分页](#切片与分页) · [命令行与 Python API](docs/usage.md)

![一张环湖行程长图沿两处空白分成三张，插画、行程表和清单各占一张](examples/preview.png)

[查看示例原图](examples/lakeside.png) · 720 × 2370 像素 · 示例中的行程和地点均为虚构。

## 快速开始

下载并解压仓库，或通过 Git 克隆。进入包含 `SKILL.md` 的目录，使用 Python 3.8 或更高版本运行以下命令。

```bash
python -m pip install -r requirements.txt
python scripts/smart_split_long_image.py examples/lakeside.png -o output/trip --cut-policy widest --pdf output/trip.pdf --json
```

打开 `output/trip/` 查看三张切片，或打开 `output/trip.pdf` 查看三页 PDF。示例中的两个切口分别落在第 765 和 1564 像素处，行程表完整保留在第二页。换成自己的图片时，建议使用新的输出目录和 PDF 文件名，避免覆盖同名文件。

## 作为技能使用

将 [SKILL.md](SKILL.md)、[scripts/](scripts/) 和 [references/](references/) 一起放在客户端的 `long-image-split/` 技能目录中。使用 Codex 时可放在 `~/.agents/skills/long-image-split/`，使用 WorkBuddy 时可放在 `~/.workbuddy/skills/long-image-split/`。确保客户端使用的 Python 已安装 Pillow。

附上原图后，可以试试这些说法。

> 帮我总结这张聊天长截图，标出最后确定的时间和地点。

> 把这张账单转成表格。逐行核对金额，看不清的地方标出来。

> 按章节把这张长图分成多页 PDF，尽量把标题和正文放在一起。

脚本负责生成切片、草稿和核验图。摘要、语义判断和最终校对由能看图的 Agent 完成。

## 提取文字和表格

需要自动识别时，在同一个 Python 环境中安装可选依赖。

```bash
python -m pip install -r requirements-ocr.txt
python scripts/read_long_image.py examples/lakeside.png --mode table -o output/reading
```

阅读命令输出 JSON 索引。使用本地 RapidOCR 运行上例后，打开 `output/reading/draft.txt` 就能看到按制表符分列的行程表。

| 时间 | 地点 | 活动 |
| --- | --- | --- |
| 09:00 | 北岸码头 | 集合出发 |
| 10:30 | 芦苇栈道 | 观察水鸟 |
| 12:00 | 湖畔草坪 | 野餐休息 |
| 15:30 | 西侧观景台 | 拍照返程 |

### 选择阅读方式

| 阅读方式 | 适用情况 |
| --- | --- |
| `--mode auto`（默认） | 根据连续内容区和分隔线选择文字、表格或视觉阅读 |
| `--mode text` | 优先提取文章、通知或说明书的文字 |
| `--mode table` | 提取表格，并提供覆盖整张图的核验材料 |
| `--mode visual` | 直接看插图、排版或聊天气泡，跳过 OCR |

- **有 OCR 结果时**，打开 `draft.txt` 查看草稿，按 `lines.json` 中的坐标和 `check_*.png` 局部原图核对。合并单元格、无边框表格、金额、日期、代码都可能读错。
- **没有 OCR 时**，查看索引里的 `slices` 和 `reason`。未安装引擎、识别失败、未读出文字或原图超过 4000 万像素时，脚本会提供原图或切片。
- **保存位置**由 `-o` 指定，阅读命令只接受新目录。再次运行时请换一个目录名。省略后使用独立临时目录，路径见 `directory`。处理敏感资料时，记得清理本次产生的中间文件。

## 切片与分页

切片器优先在连续空白带的中间切开。找不到合适空白时，相邻两张最多重叠 80 像素，方便核对跨页文字。读取表格时按 `overlap_top` 去重，以免重复统计。

| 目标 | 在切片命令中使用 |
| --- | --- |
| 尽量沿段落间的大空白切开 | `--cut-policy widest` |
| 让切片高度接近 | `--cut-policy mid` |
| 读小字密表格 | `--ratio 1.2 --format png` |
| 为较短的图片尝试分页 | `--force` |
| 导出多页 PDF | `--pdf output/pages.pdf` |
| 核对标题、卡片或表格边界 | [查看候选切口与核验流程](references/visual-cut-selection.md) |

默认高宽比不超过 2.2 时返回原图，如指定 PDF 则导出单页。只支持纵向切分。PDF 由图片组成，不含可搜索的文字层。

## 开发与许可

```bash
python -m unittest discover -s tests -v
```

测试使用合成图、仓库示例和模拟 OCR 结果，基础测试无需安装 OCR。提交问题时请使用脱敏素材。

[使用手册](docs/usage.md) · [贡献指南](CONTRIBUTING.md) · [更新日志](CHANGELOG.md) · [MIT 许可证](LICENSE) © 2026 ccches

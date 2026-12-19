# long-image-split

把一张超长竖图（长截图、聊天记录、文章长图、表格长图）**按空白行智能切成多张切片**——每片宽高比接近 3:2，文字不再被压成一条缝；可选再把切片拼成一个多页 PDF。

只依赖 Pillow，单文件脚本，零配置。

## 先看效果

- 原图：[`examples/demo_long.png`](examples/demo_long.png)（480×1790，6 个内容块）
- 切完：[`examples/slices/slice_01.png`](examples/slices/slice_01.png)、`slice_02.png`、`slice_03.png`（每片 480×不到 800，切点都落在内容块之间的空白行上）

```bash
python scripts/smart_split_long_image.py examples/demo_long.png -o examples/slices
```

## 特性

- **空白行优先**：从目标高度向上回溯最多 40% 片高，找到纯色空白行才下刀，不劈开一行字
- **硬切留重叠**：无空白行可找（长表格、满屏截图）时硬切，并保留最多 80 像素重叠，宁可重复几行不丢一行
- **比例正常不折腾**：高 / 宽 ≤ 2.2 时直接返回原图，不建目录、不产生文件
- **格式跟随源图**：`.jpg` 切 `.jpg`，其余切 `.png`，也可用 `--format` 指定
- **可选导出 PDF**：`--pdf out.pdf` 把切片一片一页拼成多页 PDF，页宽 595pt（≈ A4 宽）、等比无白边
- **可当 Agent Skill 用**：根目录 `SKILL.md` 可直接装进支持 Skills 的 AI 助手

## 安装

需要 Python 3.8 或更高版本。

```bash
pip install pillow
```

脚本本身只有 `scripts/smart_split_long_image.py` 一个文件，没有其他必装依赖。

## 用法

### 命令行

```bash
python scripts/smart_split_long_image.py 长图.jpg                     # 输出到 ./slices/slice_01.png ...
python scripts/smart_split_long_image.py 长图.jpg -o 切片目录           # 指定输出目录
python scripts/smart_split_long_image.py 长图.jpg --ratio 1.5          # 目标片高/宽（默认 1.5）
python scripts/smart_split_long_image.py 长图.jpg --tolerance 12       # 空白行亮度极差阈值（默认 12）
python scripts/smart_split_long_image.py 长图.jpg --format jpg         # 切片格式，默认跟随源图
python scripts/smart_split_long_image.py 长图.jpg --pdf 高清.pdf        # 切完再拼多页 PDF
python scripts/smart_split_long_image.py 长图.jpg -q                   # 安静模式
```

### Python API

```python
from smart_split_long_image import smart_split_long_image, slices_to_pdf

paths = smart_split_long_image("长图.jpg", out_dir="slices", ratio=1.5, tolerance=12)
# 返回切片路径列表；比例正常时返回 [原图路径]

slices_to_pdf(paths, "长图-切片.pdf")
```

### 作为 Skill 使用

把本目录整个放到 `~/.workbuddy/skills/long-image-split/`（或你使用的 Agent 的 skills 目录），`SKILL.md` 里的描述会触发「长图切分 / 长截图切开 / 长图切片」等任务。

## 它是怎么切的

1. `target_h = int(宽 × ratio)`，`overlap = min(80, target_h // 5)`。
2. 从 `y + target_h` 向上回溯最多 40% 片高，找第一条「整行最亮-最暗 ≤ tolerance」的空白行，在那里切 → 相邻片不重叠。
3. 找不到空白行 → 在 `y + target_h` 硬切，下一片起点回退 `overlap` 像素 → 相邻片有 0～80 像素重复。
4. 最后一片不足一片高时直接取到底。

## 测试

```bash
python tests/test_smoke.py -v
```

共 5 个用例：比例正常不切 / 空白行切分且逐行不丢 / 硬切保留 30px 重叠 / CLI + 多页 PDF 页数 / 非法参数报错。只用标准库 `unittest` + Pillow，不依赖网络和本机路径。

## 已知限制

- 判定空白行基于「整行像素几乎同色」，带底纹或水印的截图空白行不够纯，建议把 `tolerance` 调大到 16~24
- 只做竖向单列切分，不做横向拼接、不做 OCR
- 极大图（超过约 1.79 亿像素）会撞 Pillow 默认的像素上限，需自行调大 `Image.MAX_IMAGE_PIXELS`
- `--pdf` 要求所有切片等宽（本脚本的切片天然等宽）

## 许可证

[MIT](LICENSE) © 2026 ccches

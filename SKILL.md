---
name: long-image-split
description: 把一张超长竖图（长截图、聊天记录、文章长图、表格长图）按空白行切成多张可读切片，方便模型逐张看清文字；切片可再拼成多页 PDF。触发词：长图切分、长截图切开、长图切片、长图分批、图片太长太糊看不清、把这张长图按段裁开、长图转 PDF。
agent_created: true
---

# 长图智能切片（long-image-split）

## 适用场景

拿到一张**宽高比异常的竖长图**（例如 889×16383），直接整张读会被压成缩略图、字全糊掉。用本技能的脚本按水平空白行切成几张到十几张高宽比接近 3:2 的切片，再逐张查看或识别。

阈值：`高 / 宽 > 2.2` 才切；否则脚本直接返回原图，不做任何事。

## 一键用法

只需要 Pillow（`pip install pillow`，Python 3.8+）：

```bash
python scripts/smart_split_long_image.py 长图.jpg
# → 在 ./slices/ 下得到 slice_01.png / slice_02.png ...

python scripts/smart_split_long_image.py 长图.jpg -o 切片目录 --ratio 1.5 --tolerance 12
python scripts/smart_split_long_image.py 长图.jpg -o 切片目录 --pdf 长图-切片.pdf
python scripts/smart_split_long_image.py 长图.jpg --format jpg
```

Python API（返回值就是切片路径列表，按顺序）：

```python
from smart_split_long_image import smart_split_long_image, slices_to_pdf

paths = smart_split_long_image("长图.jpg", out_dir="slices", ratio=1.5, tolerance=12)
slices_to_pdf(paths, "长图-切片.pdf")   # 可选：一片一页，页宽 595pt，等比无白边
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `ratio` | `1.5` | 目标切片高 / 宽。`1.5` 时每片约 3:2，适合发图与阅读 |
| `tolerance` | `12` | 整行亮度极差 ≤ 它就判为空白行。背景有纹理/渐变时调大到 16~24 |
| `fmt` / `--format` | 跟随源图 | `jpg` 源默认切 `jpg`，其余切 `png` |
| `--pdf` | 无 | 切完再导出多页 PDF（要求所有切片等宽） |

## 切法（脚本内部逻辑）

1. 算出目标片高 `target_h = int(宽 × ratio)`、硬切重叠 `overlap = min(80, target_h // 5)`。
2. 从 `y + target_h` **向上回溯最多 40% 片高**，找第一条纯色空白行，在那里切；相邻两片不重叠、不切字。
3. 回溯范围内找不到空白行（典型：长表格内部、满屏截图）→ 在 `y + target_h` 硬切，下一片起点回退 `overlap` 像素，宁可重复几行也不把一行字劈成两半。
4. 最后一片不足一片高时直接取到底。

## 读完切片的方法

1. 用 `slice_01`、`slice_02`… 顺序逐张打开（每张单独一次读图，别合并阅读假设）。
2. 空白行切的相邻片首尾无缝衔接；**硬切的相邻片有 0～80 像素重复**，看到重复行属正常，不是错位。
3. 跨片的表格行/标题可能各露一半，用两侧内容互相补齐。
4. 切片总数较多时，每读完 3～4 张顺手确认一下衔接处（上一片末尾 / 下一片开头能否接上），防止漏段。

## 常见坑

- 长边超大的图可能触发 Pillow 的 `DecompressionBombWarning/Error`（约 1.79 亿像素上限），先 `Image.MAX_IMAGE_PIXELS = None` 或调大上限。
- 判定只认「一行内像素几乎一致」；带底纹、水印的截图空白行不纯，优先把 `tolerance` 调大，仍不行就接受硬切重叠。
- 脚本只做**竖向单列**切分，不做横向拼接、不做 OCR；转文字请配合视觉模型逐片读取。
- 切片目录会自动创建；宽高比正常时不会创建目录，也不会产生任何文件。

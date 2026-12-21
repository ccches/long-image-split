# 更新日志

本项目所有值得记录的变更都会写进这个文件。
格式参照 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [未发布]

## [1.0.0] - 2026-12-21

- 新增统一入口、混合阅读、三档核验、聊天侧别与时间、无边框表格推断、全文核对和精简索引。
- 新增 smart 多页切口评分和可选文字框保护。修正硬切预览的重叠区域，按条带扫描空白，分批导出 PDF。
- 校准 RapidOCR 1.2.3 的短文本分数，保留原始分数和重点字段坐标。加入真实 OCR 回归和可复现的评测脚本。
- **兼容性变更**　已有输出默认受到保护。旧命令需显式添加 `--overwrite`，Python API 对应 `overwrite=True`。`--clean` 只清理额外的旧切片。像素限制改为严格上限。

- 新增 `scripts/read_long_image.py`，可按内容自动选择本地 OCR、表格核对或视觉切片，也可手动指定。提供文字草稿、原图坐标与局部核验图。
- OCR 可选。缺少引擎或识别失败时回退到原有切片流程，切片和 PDF 命令保持兼容。
- 精简技能入口，将挑选切口的步骤移至 `references/visual-cut-selection.md`，补充阅读测试。
- 增加可复现的行程长图和切片对照图，分开列出基础依赖与可选 OCR 依赖，并补充 Windows 测试配置。

## [0.3.0] - 2026-12-20

### 新增

- **切点策略 `--cut-policy default|widest|mid`**：`default` 保持原有“窗口内最靠下空白带”行为；`widest` 取窗口内最宽空白带（容易落在标题/卡片/表格边界）；`mid` 取中点最接近目标片高的一条。同时写入 `SplitResult.cut_policy` / `--json` 输出
- **两段式视觉挑缝**：
  - `--plan PLAN_JSON`：只生成计划不切片，输出 `plan.json`（每个切缝窗口的 `slice_start`、`window_y`、`target_y`、`candidates[]`、`suggested`、`suggested_y`、`auto_hard_cut`、`contact_sheet`）与每个窗口的候选接触表 `<stem>_w<seam>.png`（双列排布，单元内切口上下各 70px 放大，红线标切点，`[SUGGESTED]` 标几何推荐）
  - `--plan-after CUTS`：在已确定的前缀切点之后重新规划剩余窗口（`seam` 编号顺延，`prefix_cuts` 写入计划 JSON）
  - `--cuts CUTS`：按指定切点切片，接受 y 坐标数组 / `[{y: ...}]` / 带 `selections`（`{seam, id}` 或 `{seam, y}`，支持 `prefix_cuts` 拼回）的 plan 对象；每个切点逐条校验落在当前实际窗口的合格空白带内，否则报错并列出本窗口可选切点
  - `--seam-preview PNG`：切片后导出切缝核验图，每条切缝上下各 70px 放大，红线标切口（硬切另用蓝线标下片起点）
  - 新增 API：`build_cut_plan(...)`、`load_cuts_spec(...)`、`render_seam_preview(...)`；`smart_split_with_info` / `smart_split_long_image` 新增 `cut_policy`、`explicit_cuts` 参数
- **测试扩展**：新增 4 个用例（策略选择、`--plan` 候选接触表、`--cuts` 多种格式与非法切点拒绝、`--plan-after`、`--seam-preview` 与 PDF 联动），共 19 个用例

### 重构与改进

- 空白带分析改为整图一次扫描生成 `BlankBand` 列表，窗口内候选统一由 `_candidates_in_window` 枚举（超大空白区域沿用旧版上下扩展范围截断，保持 `default` 行为兼容）
- 文档（README / SKILL.md）补充视觉挑缝流程、挑选优先级、接触表识别卡底纹空白带的注意事项与 `--plan-after` 刷新方法

## [0.2.0] - 2026-12-20

### 新增

- **连续空白带中点切分**：新增 `--min-blank`（默认 6px），避免误切字符内部 1px 缝隙，并在空白带中点下刀让上下片保留自然留白
- **边缘抗干扰**：新增 `--margin`（默认 0.03），判定空白带时忽略左右极窄边缘，绕开滚动条和窗口外框
- **末尾残片合并**：新增 `--tail-merge`（默认 0.2），自动吸收极矮尾片
- **结构化输出与 API**：新增 CLI `--json` 选项与 `smart_split_with_info` / `SplitResult` / `SliceInfo`，返回每片路径、坐标、`cut_type` 和 `overlap_top`
- **灵活控制项**：新增 `--aspect-limit` / `--force`、`--quality`（JPG 默认质量 92 且关闭色度下采样）、`--clean`（清理旧切片）、`--max-pixels`（默认 5 亿，传 `0` 不限制）
- **测试扩展**：`tests/test_smoke.py` 扩展至 15 个用例，覆盖新特性与边界条件

### 修复与改进

- 自动应用 `ImageOps.exif_transpose`，正确处理带 EXIF 旋转标记的图片
- 透明底 PNG（RGBA/LA/调色板透明）在空白带检测和导出 JPG/PDF 时自动铺白底，不再变黑
- 保护极窄图 `int(w * ratio) == 0` 死循环风险；超过 99 片自动按总片数动态补零（如 `slice_001`）
- CLI 捕获 `DecompressionBombError` 并给出 `--max-pixels 0` 提示
- 修复 `slices_to_pdf` 中图片句柄释放及 `page_width_pt <= 0` 校验
- 重构 `SKILL.md` 为面向 Agent 的执行规范（脚本路径、临时目录清理、硬切重叠去重策略），并修正示例文档中 `.jpg` 输入输出扩展名不一致的笔误

## [0.1.0] - 2026-12-19

首个公开版本。

### 新增

- 切片脚本 `scripts/smart_split_long_image.py`：空白行优先、找不到则硬切留 80px 重叠
- 命令行：`input` / `-o` / `--ratio` / `--tolerance` / `--format` / `--pdf` / `-q` / `--version`
- Python API：`smart_split_long_image(...)`、`slices_to_pdf(...)`
- `--pdf`：切片一片一页拼成多页 PDF，页宽 595pt、等比无白边
- `SKILL.md`：可作为 Agent Skill 安装使用
- `tests/test_smoke.py`：5 个冒烟用例（不丢行校验、重叠校验、CLI 与 PDF 页数）
- `examples/`：示例长图与切片
- MIT 许可证、GitHub Actions 测试流水线

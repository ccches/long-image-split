# 更新日志

本项目所有值得记录的变更都会写进这个文件。
格式参照 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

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

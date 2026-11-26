# 来源与许可状态

Copyright 2026 aa2246740 and contributors.

本项目自有代码与文档采用 [Apache License 2.0](LICENSE)，适用范围见 [LICENSE-SCOPE.md](LICENSE-SCOPE.md)。

v2（本分支）的规则、提示词、技能和代码全部原创，依据是 [docs/v2/SPEC.md](docs/v2/SPEC.md)。v1 从第三方提取的规则文件、适配提示词、三个技能文本及其测试已在 v2 的第一个代码提交之前删除，`tests/test_clean_room.py` 防止它们被重新引入。

v2 包 `agent_ready/` 中少数通用函数（快照指纹、命令运行与输出采集、状态目录与原子写入、问题列表）改写自 v1 本项目自写的模块（`agent_readiness/repository.py`、`agent_readiness/cli.py`、`agent_readiness/report.py`、`agent_readiness/validation.py`），来源在对应提交信息和函数注释里注明。

v1 的历史保持原样留在 Git 历史里（固定在标签 `v0.1.0`），不重写；那些历史文件的来源说明和第三方排除项照旧适用，见该标签下的 NOTICE.md 和 LICENSE-SCOPE.md。v2 的文件树里不含那 6 个排除文件，`tests/test_clean_room.py` 防止它们回来。

Agent Ready 独立维护，与任何第三方工具厂商没有隶属、赞助或官方认证关系。

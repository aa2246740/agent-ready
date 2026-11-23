# Agent instructions

先读 [README.md](README.md) 和 [docs/v2/SPEC.md](docs/v2/SPEC.md)。规格是唯一依据，规格里没写的功能不加。

- v2 的规则、提示词、技能全部原创。不要引入 v1 的规则文件、提示词或技能文本；`tests/test_clean_room.py` 会拦。
- CLI 只用 Python 标准库，兼容 Python 3.9 及以上，不加第三方运行依赖。
- CLI 在目标仓库里只写 `.agent-ready/profile.json`；结果账、收据、副本、临时文件一律放在仓库外。
- 开发检查：`python3 -m unittest discover -s tests -v`。跳过不算通过。
- 回复使用简体中文。

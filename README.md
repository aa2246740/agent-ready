# Agent Ready v2（试点版，开发中）

v2 的唯一依据是 [docs/v2/SPEC.md](docs/v2/SPEC.md)。审查记录见 [docs/v2/REVIEW_LOG.md](docs/v2/REVIEW_LOG.md)。

本分支已删除 v1 的规则、提示词、技能和全部 v1 代码；来源与许可见 [NOTICE.md](NOTICE.md) 和 [LICENSE-SCOPE.md](LICENSE-SCOPE.md)。

## 开发检查

只用 Python 标准库，Python 3.9 及以上：

```sh
python3 -m unittest discover -s tests -v
```

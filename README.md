# Agent Ready v2（试点版）

让仓库和在里面干活的 agent 按“先对齐、再自主交付”的方式工作，并用机器证据回答七个问题：判断力、对齐单、裁判、记忆、接手、边界、收尾。唯一依据是 [docs/v2/SPEC.md](docs/v2/SPEC.md)，审查记录见 [docs/v2/REVIEW_LOG.md](docs/v2/REVIEW_LOG.md)。

本分支已删除 v1 的规则、提示词、技能和全部 v1 代码；来源与许可见 [NOTICE.md](NOTICE.md) 和 [LICENSE-SCOPE.md](LICENSE-SCOPE.md)。

## 组成

- CLI（只用 Python 标准库，Python 3.9 及以上）：`init`、`validate`、`verify`、`entropy`、`record`、`status`。
- 技能：[skills/agent-ready-align/SKILL.md](skills/agent-ready-align/SKILL.md)（对齐、交付说明、什么时候记账）。`assess` 技能还没写。

不装也能用：`python3 scripts/agent_ready.py <命令> --repo /path/to/project`。

## 命令

| 命令 | 做什么 |
| --- | --- |
| `init` | 扫描仓库，起草 `.agent-ready/profile.json`，看不准的写 `TODO`。不覆盖已有文件。主人确认、去掉全部 TODO 后才生效。 |
| `validate` | 校验 profile 和结果账，报出没有归属任何组件的已跟踪文件占比。 |
| `verify` | 在仓库外用 `git worktree add --detach` 建副本，跑 `setup_cmd` 和 `judge.cmd`（只透传 `judge.env` 声明的变量，按 `timeout_s` 截断），解析通过名单，签发收据，再 `git worktree remove`。`judge.safe_in_copy` 不是 `true` 时拒绝运行，记“待证（未确认副本安全）”。 |
| `verify --inject <缺陷事件号>` | 注入测试（手动流程）：按缺陷的 `fix` 造出“修复前的产品 + 现行测试”，只跑这条缺陷的回归用例，判断拦没拦住。取样按组件取最近 2 个机器可判的缺陷，不挑。 |
| `entropy` | 熵账：必读体积、未跟踪条目、worktree 和分支（已合并、未合并）、临时目录的数量和年龄，超出预算的单列。 |
| `record <事件>` | 结果账，只追加：`align`、`start`、`status`、`contact`、`defect`、`deliver`、`audit`、`correction`。`record show <任务号>` 按任务折叠。 |
| `status` | 按机器证据算每个组件七问的状态（无 / 有 / 在用 / 被证实）、待证和人判残余。 |

### 裁判的通过名单

`judge.cmd` 的输出用下面两种协议之一，按整行精确匹配，不做子串匹配：

- 每行 `PASS <用例名>`（还可以有 `FAIL`、`SKIP`、`ERROR` 行）；
- pytest `-rA` 的 short test summary 里的 `PASSED <nodeid>` 行。输出里出现 pytest 的 `test session starts` 时只用这一种。

`SKIPPED`、`XFAIL`、`XPASS` 不算通过。注入测试会设环境变量 `AGENT_READY_CASE=<用例名>`；裁判支持的话可以只跑这一条，不支持就跑全套，这时别的用例也失败就不算拦住。

### 写在哪里

- CLI 在目标仓库里只写 `.agent-ready/profile.json`。
- 结果账、收据、日志、熵账、试点数据都在仓库外：`${XDG_STATE_HOME:-~/.local/state}/agent-ready/<仓库标识>/`。仓库标识按 `git rev-parse --git-common-dir` 的真实路径定，同一仓库的所有 worktree 共用一本账。
- 副本建在系统临时目录（或 `--copy-root`），必须在仓库外，用完删除。

档位（§2.4）只写进状态目录的 `pilot/`，报告里不显示。

## 开发检查

```sh
python3 -m unittest discover -s tests -v
```

测试只用标准库 `unittest`，临时仓库建在系统临时目录下（设 `TMPDIR` 可以换位置），测完删除。跳过不算通过。

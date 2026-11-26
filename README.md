# Agent Ready v2

让仓库和在里面干活的 agent 按“先对齐、再自主交付”的方式工作：主人提需求，agent 可以拒绝、反提方案、一次问清；对齐之后自己实现、自己验证，只在约好的人工测试时找主人。工具用机器证据回答七个问题（见下面“七问”），每件任务记进结果账。

**v2 取代 v1。** v1 固定在标签 `v0.1.0`，需要旧版就检出那个标签。v2 是试点版，规格见 [docs/v2/SPEC.md](docs/v2/SPEC.md)。

## 安装

```sh
pipx install .        # 或 pip install .；要联网下载构建工具 setuptools（77 以上）
agent-ready --help
```

没网、但已经装了 setuptools 77 以上时，用 `pip install --no-build-isolation .`。

不想装也行：`python3 scripts/agent_ready.py <命令>`，效果一样。两份技能里写的 `agent-ready <命令>` 就是指装好的命令，没装就换成这一行。只需要 Python 3.9 以上和 git，没有别的依赖。

## 五分钟上手

一个用 `unittest` 的小项目：`calc/` 是代码，`tests/test_*.py` 是测试，已经 `git init` 并提交过。

```sh
cd my-project
agent-ready init                 # 起草 .agent-ready/profile.json，看不准的写 TODO
$EDITOR .agent-ready/profile.json  # 把 TODO 改掉，改完像下面这样
agent-ready validate             # 校验 profile；会提醒你核对“副本安全”
git add .agent-ready && git commit -m "agent-ready profile"
agent-ready verify               # 在仓库外的临时副本里跑裁判，签发第一张收据
agent-ready status               # 七问状态；开头会打印状态目录
```

最小的 profile（`init` 已经替你填好裁判命令、预算，并把 `tests/` 并进了 `calc`）：

```json
{
  "version": 2,
  "components": [
    {"id": "calc", "paths": ["calc/", "tests/"], "type": "library", "product": true, "risk": "reversible",
     "judge": {"cmd": "python3 -m unittest discover -s tests -v", "timeout_s": 600, "setup_cmd": "",
               "env": [], "gaps": "", "safe_in_copy": true},
     "human_residuals": []}
  ],
  "must_read": ["README.md"],
  "knowledge": {"constraints": "README.md"},
  "authority": {"source": "", "gates": []},
  "alignment_records": "records/",
  "temp_roots": [],
  "budgets": {"must_read_bytes": 20000, "untracked_max": 50, "worktrees_max": 5}
}
```

- **裁判**能输出三种格式：`unittest -v`、pytest（`-rA` 或 `-v`）、或每行 `PASS <相对路径::用例>` 加一行 `COLLECTED <N>`。用例名要带相对路径，比如 `tests/test_calc.py::TestCalc::test_add`，否则记待证。
- **裁判的 PATH 是固定的** `/usr/bin:/bin:/usr/sbin:/sbin`，所以 `python3` 是系统自带的那个。要用 venv 就写 `.venv/bin/python -m unittest …`，或者把 `PATH` 写进 `judge.env`。verify 会打印裁判实际用的程序。
- `records/` 放对齐单，是仓库内的相对目录，建议加进 `.gitignore`。

`verify` 输出 `calc：ran（跑通），通过 2 个用例`、退出码 0，`status` 里 Q3 是“在用”，就算拿到第一张有效收据。

### 副本安全（`safe_in_copy`）

`verify` 只在主人确认过之后才跑裁判。确认前请核对四条，都满足再把 `judge.safe_in_copy` 改成 `true`：

1. 裁判和 `setup_cmd` 只读写副本目录和它自己的临时目录；
2. 不联网，或者只访问你同意的地址；
3. 不推送、不发布、不改远端；
4. 不碰真实设备、用户数据和付费资源。

## 一件任务：从对齐到交付

非 routine 的任务先写对齐单（模板和批准行的写法见 [align 技能](skills/agent-ready-align/SKILL.md)，开头就有能直接复制的范例）。批准线以上没写出处的定论（“兼容”“稳定低于 N 秒”这类），`status` 会提醒；“估计 / 预计”只管同一分句，“估计 3 秒，稳定低于 900 秒”照样提醒。主人批准后：

```sh
agent-ready record align   --task T2 --components calc --difficulty standard --risk reversible --owner-minutes 5 --outcome started
agent-ready record start   --task T2 --alignment-ref records/T2.md --base-ref HEAD
# ……实现、提交、verify……
agent-ready record defect  --task T2 --path "除以零报错" --from review --q Q3 --fix commit:<修复提交> --regression tests/test_calc.py::TestCalc::test_div_zero
agent-ready record deliver --task T2 --delivery-note-ref "records/T2.md#交付：T2" --head-ref HEAD
agent-ready record audit   --task T2 --by "复审员" --checked "calc|none"
agent-ready record show T2
```

`--path` 写验收表里那一条的“条目”原文；`--q` 写这个缺陷是从哪一问漏过去的（`Q1`–`Q7`，例如复审发现测试没覆盖就是 `Q3`）。routine 任务只在对话里写两行对齐，`alignment_ref` 记 `inline`。

## 七问

| 问 | 问的是什么 | 凭什么升到“在用” |
| --- | --- | --- |
| Q1 判断力 | agent 能不能有依据地说“不” | 最近 5 件非 routine 的对齐单在批准线以上引用了 `knowledge` 里登记的文件（`文件#小节`） |
| Q2 对齐单 | 能不能一次问清 | 最近 5 件都有对齐单和能回读的批准出处，批准早于开工 |
| Q3 裁判 | agent 能不能自己判对错 | verify 收据有效；交付说明里机器判的用例都在通过名单里 |
| Q4 记忆 | 犯过的错会不会再犯 | 账上至少一条机器可判的缺陷，回归用例都在通过名单里 |
| Q5 接手 | 换个 agent 能不能接上 | 冷启动测验通过（assess 技能做），必读文件在体积预算内 |
| Q6 边界 | 哪些事能自己做 | 最近 5 件都做过越权核对、越权为 0，登记的闸门都装了 |
| Q7 收尾 | 会不会越做越脏 | 跑过 `entropy`，预算设好了 |

状态从低到高是“无 < 有 < 在用”。routine 任务不算进 Q1、Q2；账上还没有任务时，大多数问最高只到“有”，这是诚实的起点。**待证**是机器本来能判、暂时缺环境或证据的部分；**人判残余**是永远只能由人判的部分（例如真机测试），登记在 `human_residuals` 里，不拦状态。“熵账”就是必读体积、未跟踪条目、worktree 和分支的计数。

## 退出码

| 码 | 含义 |
| --- | --- |
| 0 | 通过 |
| 1 | 有待证、发现或失败（输出里会写原因） |
| 2 | 参数、profile 或仓库有错，什么都没跑 |
| 3 | 副本清理核对失败 |

## 写在哪里

CLI 在你的仓库里只写 `.agent-ready/profile.json`。账本、收据、日志、报告都在状态目录 `${XDG_STATE_HOME:-~/.local/state}/agent-ready/<仓库标识>/`，`status` 开头会打印它；`status --report` 不给路径就写到那里的 `report.md`。

## 技能和更多

- [align 技能](skills/agent-ready-align/SKILL.md)：对齐、交付说明、什么时候记账。
- [assess 技能](skills/agent-ready-assess/SKILL.md)：给仓库评七问状态。第一天的体检不保证找出已知问题，靠结果账持续改进。
- [docs/REFERENCE.md](docs/REFERENCE.md)：全部命令、裁判运行环境、通过名单格式、收据、裁判层和延后码、评估口径、冷启动测验文件。
- [docs/INTERNALS.md](docs/INTERNALS.md)：威胁模型、为什么暂不给“被证实”、已知限制。
- 来源与许可：[NOTICE.md](NOTICE.md)、[LICENSE-SCOPE.md](LICENSE-SCOPE.md)，Apache-2.0。

## 开发检查

`python3 -m unittest discover -s tests -v`：只用标准库，临时仓库建在系统临时目录（设 `TMPDIR` 可以换），跳过不算通过。

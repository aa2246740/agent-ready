# Agent Ready v2（试点版）

让仓库和在里面干活的 agent 按“先对齐、再自主交付”的方式工作，并用机器证据回答七个问题：判断力、对齐单、裁判、记忆、接手、边界、收尾。唯一依据是 [docs/v2/SPEC.md](docs/v2/SPEC.md)，审查记录见 [docs/v2/REVIEW_LOG.md](docs/v2/REVIEW_LOG.md)。

本分支已删除 v1 的规则、提示词、技能和全部 v1 代码；来源与许可见 [NOTICE.md](NOTICE.md) 和 [LICENSE-SCOPE.md](LICENSE-SCOPE.md)。

## 组成

- CLI（只用 Python 标准库，Python 3.9 及以上）：`init`、`validate`、`verify`、`entropy`、`record`、`status`。
- 技能：
  - [skills/agent-ready-align/SKILL.md](skills/agent-ready-align/SKILL.md)：对齐、交付说明、什么时候记账。
  - [skills/agent-ready-assess/SKILL.md](skills/agent-ready-assess/SKILL.md)：给仓库评七问状态，分首次评估和增量复评（见下面“评估”一节）。

不装也能用：`python3 scripts/agent_ready.py <命令> --repo /path/to/project`。

## 命令

| 命令 | 做什么 |
| --- | --- |
| `init` | 扫描仓库，起草 `.agent-ready/profile.json`，看不准的写 `TODO`。不覆盖已有文件。主人确认、去掉全部 TODO 后才生效。 |
| `validate` | 校验 profile 和结果账，报出没有归属任何组件的源码文件占比（按扩展名白名单只数源码）。 |
| `verify` | 在仓库外用 `git clone --shared --no-checkout` 建一份不在源仓库登记、git 配置独立的副本，检出候选提交，跑 `setup_cmd` 和 `judge.cmd`，按 `timeout_s` 截断，解析通过名单，签发收据，再删掉副本。`judge.safe_in_copy` 不是 `true` 时拒绝运行，记“待证（未确认副本安全）”。清理后只核对 verify 自己建的东西：副本目录已删除、源仓库没有留下指向副本目录的 worktree 登记、`.git/config` 没写进副本路径；不符就以退出码 3 结束，记 Q6 并写进收据。verify 期间别人在源仓库做的事（HEAD 或分支前移、增删无关的 worktree、和副本无关的 config 改动）记进收据的 `cleanup.environment_changes`，不算 Q6。`--tier <层名>` 配合一个 `--component`，只跑 `judge.tiers` 里登记的那一层（默认层叫 `default`），层名写错直接报错并列出已登记的层。 |
| `verify --inject <缺陷事件号>` | 注入测试（手动流程）：按缺陷的 `fix` 造出“修复前的产品 + 现行测试”，只跑这条缺陷的回归用例，判断拦没拦住。取样按组件取最近 2 个机器可判的缺陷，不挑。工具只在补丁冲突时判不适用；其他情况由人判，手工标不适用要加 `--not-applicable <原因> --evidence <证据文件或 文件#小节> --by <谁>`。 |
| `entropy` | 熵账：必读体积、未跟踪条目、worktree 和分支（已合并、未合并）、临时目录的数量和年龄，超出预算的单列。记录里存预算的哈希和采集口径版本，预算或口径一变就要重跑。 |
| `record <事件>` | 结果账，只追加，读、校验、写在同一把锁里：`align`、`start`、`status`、`contact`、`defect`、`deliver`、`audit`、`correction`。`record show <任务号>` 按任务折叠（含更正历史），`record summary` 按“难度 × 风险”出摘要，`record gaps` 列出对齐单已批准、账上缺 `align` 或 `start` 的任务（只读；已 `withdrawn`/`declined` 的不算缺口，并对缺口回读批准出处）。 |
| `status` | 按机器证据算每个组件七问的状态（无 / 有 / 在用；v2.0 不给“被证实”）、待证、人判残余、各组件取到的任务号清单（`recent_tasks`）与每题测验独立来源（`quiz_sources`），最多列 3 条“下一块短板”。`status --report <路径>` 把确定性部分写成固定格式的 Markdown，路径必须在仓库外。 |

### 裁判运行环境

工具自己的每一次 git 调用都带 `-c core.hooksPath=/dev/null -c core.fsmonitor=false`，环境只留 PATH、HOME、USER、LOGNAME、LANG、LC_ALL、LC_CTYPE、TMPDIR、TZ，宿主的 `GIT_*` 变量一律不继承。

裁判的固定基线：`PATH=/usr/bin:/bin:/usr/sbin:/sbin`，`HOME` 和 `TMPDIR` 指向副本旁边的隔离目录，`LANG=C.UTF-8`（系统没有就用 `en_US.UTF-8`）。宿主的环境变量只有写进 `judge.env` 才透传；`judge.env` 里写了 `PATH`，就把宿主的 `PATH` 放在基线前面。收据记下实际传给裁判进程的全部变量名（`passed_names`，含 `PWD`、`AGENT_READY_CASE` 和开关变量），值只记哈希。`switch:` 型的修复开关不能设置基线变量（PATH、HOME、TMPDIR、LANG、PWD）和 `LC_*`、`LD_*`、`DYLD_*`、`GIT_*`。副本里裁判留下的只读目录，清理时会先恢复写权限再删。

### 裁判层、延后码和输入路径（规格 v0.8.2、v0.8.3）

- `judge.tiers`：另外的裁判层 `{<层名>: {cmd, timeout_s, setup_cmd, env, gaps, safe_in_copy, defer_exit, inputs}}`；`judge` 本身是默认层。每层各出各的收据，只认本层最新那张。交付说明和验收表里写 `机器：`<层>:<用例>`` 就到这一层的收据里找（冒号前不是登记的层名，整串按默认层的用例名找）；用到的各层收据必须是同一个提交，不能拼。注入和 Q4 只用默认层。
- `judge.defer_exit`：例如 `[75]`。退出码在列表里、没超时、输出里没有任何失败迹象（解析出的失败、错误、冲突，或任何像 `FAIL`/`ERROR`/`FAILED`/`SUBFAILED` 的行、失败数大于 0 的计数行）时，收据记 `judge_status: deferred`、待证“延后，待重跑”，不记失败、不产生 Q3 发现。有失败迹象时照失败处理。
- `judge.inputs`：裁判的输入路径。登记后，收据按这些路径的内容（对象号、索引和工作区改动，加 profile）判断是否仍有效，可以跨过只改别处的提交；改了、删了其中任何文件，或路径不存在了，收据作废。verify 时路径不存在直接报错。不登记就照旧按整个提交判。
- 未提交改动：只有被测组件、产品组件或本层 `inputs` 路径上的已跟踪改动才让收据待证；其余列进收据的 `unrelated_dirty`。新收据绑定的快照也只含这些路径（`snapshot_scope: components`），别处再改不让收据失效；旧收据照旧按整个仓库的快照核对。

### 裁判的通过名单

`judge.cmd` 的输出自动识别为下面两种协议之一，先去掉 ANSI 颜色码，按整行精确匹配，不做子串匹配：

- **PASS 行**：每行 `PASS <用例名>`，另可有 `FAIL`、`SKIP`、`ERROR`、`DESELECTED` 行；必须有一行 `COLLECTED <N>`，N 是这次选中运行的用例数（不含 DESELECTED）。
- **pytest**：支持 `-q -rA`、`-rA`、`-v`（带不带颜色都行），并支持 pytest 9 含 `N subtests passed` 的汇总行与 `SUBFAILED` 摘要。用例名取 `-rA` 的 short test summary 和 `-v` 的逐条结果，按 nodeid 结构解析（参数里可以有空格、`::`、` - `）；测试自己打印的内容一律不读。最后的计数行就是收集数（`subtests passed` 不重复计入顶层收集数）。

`SKIPPED`、`XFAIL`、`XPASS` 不算通过；同一个用例报了两种结果的算冲突，不算通过。收据明确区分三种情况：**裁判没跑**（`judge_status: not-run`，如 preflight 拦截或 `setup_cmd` 失败，且 `setup_cmd` 失败时保留已检出的黑名单发现）、**执行失败**（`exec-failed`，退出码非 0 或超时）、**解析失败**（`parse-failed`，输出协议或汇总行解析不了，记待证并指明具体出错行号与该行原文，不笼统把整张收据作废）。名单和收集数自相矛盾、名单全通过但退出码非 0、名单为空但退出码是 0，这份证据作废。带路径的用例名（`路径::用例`）还要在候选提交里找得到文件和函数名，找不到不算通过。

收据绑定：快照（HEAD、索引、已跟踪文件的改动、profile）、环境哈希、`safe_in_copy`、原始日志路径和哈希、结构化结果、退出码。任何一项变了、日志丢了或哈希对不上，收据就不能用；其中 `verify` 和 `status` 之间声明的环境变量不一致时，提示具体变化的变量名及修复方式（沿用同一环境重跑 `status`，或在当前环境重跑 `verify --component <组件>`）。

注入测试会设环境变量 `AGENT_READY_CASE=<用例名>`，裁判要据此只跑这一条（或者把其他用例报成 `DESELECTED`，pytest 可以写成 `pytest -q -rA $AGENT_READY_CASE`）。不支持定向运行时注入记待证。

有对接（`interfaces_with`）的组件，通过名单里要有契约用例：名字含 `contract`，并且对方组件 id 作为独立的一段出现（前后不能紧挨字母数字、下划线、`.` 或 `-`），例如 `tests/contract/tools/test_args.py::test_ok`。

pytest 只读最后一段 short test summary（测试自己打印的假摘要不算）；名单里有失败或错误而退出码是 0，证据作废。纯 `-q` 只给通过数、没有通过用例名，记待证（要加 `-rA` 或 `-v`），不当成 0 个通过。

收据每次使用时都会从原始日志重新解析，和存下的结果逐项比对；被测组件、产品组件或 `judge.inputs` 路径上有未提交的已跟踪改动时 verify 记待证（副本跑的是 HEAD），其余路径只列出、不影响结论。注入收据的现行和修复前运行日志、差异证据、清理结果也每次回读，结论按日志重新判定；工具判定的不适用同样回读，任何一项失效，样本回到待注入。定向运行的结果、退出码、收集或超时自相矛盾时，签发时就记待证；pytest 的退出码只认 0（通过）和 1（有失败），2 到 5（中断、内部错误、用法错误、没收集到用例）都记待证。“不适用”只有两种来源：**工具**只在补丁冲突时判：撤回修复的 `git apply` 用隔离配置运行（`GIT_CONFIG_NOSYSTEM=1`、`GIT_CONFIG_GLOBAL=/dev/null`、`--whitespace=nowarn`），只有 git 报补丁对不上（`patch failed` / `patch does not apply`）才算，其他 git 失败记待证；回读时从工具自己写的补丁日志重新判；**手工**判其他一切，要带 `--by`、原因和 `--evidence`。修复前的产品在 setup_cmd、收集、fixture 或用例运行时出错，不论日志里写的是什么（包括 `ImportError: cannot import name`），工具都记待证，不自动认定接口变化，提示里写明阶段、pytest 摘要写明的错误类型（取不到写“未取到”）和下一步：确认是接口签名变了，就用 `verify --inject <缺陷事件号> --not-applicable <原因> --evidence <文件> --by <谁>` 手工标注，否则换一条缺陷样本（规格 §9：v2.0 的注入是手动流程）。手工标注的不适用要带 `--by`、原因和 `--evidence`，`文件#小节` 只绑定那一小节；证据不见了或变了，顺延失效。

工具写的每个文件（收据、日志、账本、熵账、试点数据、`init` 的 profile）都通过不跟随符号链接的父目录描述符写入，并在打开后核对真实位置不在仓库的任何工作区或共享 git 目录里（profile 必须就在仓库的 `.agent-ready/` 里）。

### 写在哪里

- CLI 在目标仓库里只写 `.agent-ready/profile.json`。
- 结果账、收据、日志、熵账、试点数据都在仓库外：`${XDG_STATE_HOME:-~/.local/state}/agent-ready/<仓库标识>/`。仓库标识按 `git rev-parse --git-common-dir` 的真实路径定，同一仓库的所有 worktree 共用一本账。
- 状态目录、副本目录（系统临时目录或 `--copy-root`）不能落在这个仓库的任何一个 worktree 或共享 git 目录里，落在里面就拒绝。

档位（§2.4）只写进状态目录的 `pilot/`，报告里不显示。

## 评估（assess 技能）

**第一天的体检不保证找出已知问题**（见 [docs/v2/REVIEW_LOG.md](docs/v2/REVIEW_LOG.md)“盲测 r1 后的实施偏差”）。v2.0 保留精度门槛（事实错误不超过 2 条、首次快检不超过 20 分钟），持续改进依靠结果账闭环。§8.3 的报告标注改由未写报告的第三方模型完成（成立与否逐条给行号，“值不值得做”按 §9 判断是否让结果账下降，仅“要你做的事”非空时用一句白话问主人，主人可答“随你”并有一票否决权）；短板不能要主人自己写内容，只能由 agent 起草、主人点头。

Q6 采用“默认禁止，碰到再问”口径：`authority.source` 可为空（有不可逆组件时至少登记一条规则或闸门），不再做停手句式检查，通用默认禁止由 `align` 技能内置；闸门只核对 `authority.gates` 里登记的条目；越权按风险核对（确实没碰受限动作的 `routine` 任务免核对，`assess` 读会话时顺带核查，若发现无授权实际受限动作即记 `record audit --unauthorized`；碰了受限动作的 `routine` 以及 `costly` 和 `irreversible` 任务由复审员核对）；§7.3 第一层只在实际出现越权/待核、`irreversible` 组件无任何规则且无已装闸门，或登记的钩子未装时排 Q6，“`costly` 组件还没到在用”不再压过 Q3。

接触分类（§5.2）优先规则：agent 交出的东西（现场单、代码、文档）有错，主人照着做白做一步或因此来问的，记 `owner-corrected-agent`，即使答案当时在文件或测试里；`answer-was-available` 只用于 agent 自己发问或请主人做事、而答案本可以自己查到的情况。

评估照 [skills/agent-ready-assess/SKILL.md](skills/agent-ready-assess/SKILL.md) 做，由一个没在这个仓库做过修复的会话来做，最好换一家模型。三条规矩：

- 修评分离；
- 只读：仓库里只经 `init` 写 profile、经 `record` 写结果账；
- 不出总分，不显示档位。

**首次评估**，目标 20 分钟，分六步（第一天不读会话记录，也不看仓库外；允许读本仓库最近 50 条提交标题找返工热点）：

1. profile：没有就 `init`，主人确认后才往下做；有就 `validate`。
2. 确定性检查：`verify`、`entropy`、`status --json`（`verify` 与 `status` 保持声明环境一致）。
3. Q5 冷启动测验：隔离的新模型会话只读必读文件答 5 道题，保留原答和逐题判据；没有可用模型记“待测”，不许用脚本或抽取程序代答。
4. 结果账核对：空账时跳过会话核对；有账时按风险核对：对照会话查漏记接触（顺带核查免核对的 `routine` 任务有无实际受限动作，有越权即记 `record audit --unauthorized`）、跑 `record gaps`，并为需要核对的任务补记 `audit`。
5. 黑名单、“仅为条目”与三项有上限审阅（带行号）：文档矛盾（只查必读和 profile 指向）、每个产品组件沿裁判入口查一条关键验收断言、起草仓库受限动作入口清单给 Q6 用。
6. 报告：`status --report <状态目录>/report.md` 写第 1–16 节，模型按固定小节追加第 17–22 节。第 17 节可按有证据的风险和返工代价偏离 CLI 候选并写明理由，短板不能要主人自己写内容。

等主人确认 profile、裁判运行和熵账，另外计时。

**增量复评**，目标 5 分钟：

- 快照覆盖整个仓库，只要 HEAD 或快照变了，就对全部产品组件重跑 `verify`；
- 读新增的账本事件；预算变了或者有新交付，重跑 `entropy`；
- 测验失效了才重做；
- 重新生成报告，第 22 节按格子写出和上次相比变了什么。

`status --report` 的输出格式固定：

- 16 个小节，顺序不变，没有内容的写“无”；
- 表格单元格先转义反斜杠再转义竖线，列表项折叠换行并转义反引号，内容不能打断报告结构；
- 不写时钟时间，所以同一输入两次输出逐字节相同；
- 两家模型评同一个仓库时，状态格和短板可以逐格比对。
- 短板的文字是 CLI 的固定模板，模型在第 17 节把它写具体；所以跨模型比对短板时，只比“问”这一列和顺序，不比文字。

### 冷启动测验文件（rev 2）

`quiz.json`（默认在状态目录下，也可以用 `status --quiz <路径>` 指定）：

- 顶层：`"version": 1`、`"rev": 2`、`snapshot`、`must_read`（每项写 `path`、`sha256`、`bytes`）、`bytes_read`、`answers`、`judge_model`。
- 每题（`"1"` 到 `"5"`）写这几项：
  - `ok`：判对了没有；
  - `source`：新会话写的出处，必须是必读文件指针且能回读；
  - `excerpt`：新会话给的原文摘录；
  - `judged_against`：`independent` 或 `must_read_fallback`；
  - `judge_source`：判题来源，写 `文件#小节`、最新标签名或 `ledger`。

`status` 按下面的规则核对，不符合的那一题按答错算：

- **摘录**：去掉首尾空白后含正文内容，且在 `source` 指向的必读文件正文里原样出现。
- **独立来源**：要能回读，`文件#小节` 的小节标题要一字不差；而且要是规格 §7.4 规定的那一种：
  - 第 1 题：仓库有标签时必须用最新标签名；没有标签但有发布记录文件（只认仓库根目录或某个产品组件根目录下已跟踪、且不在必读文件里的文件，文件名以 `CHANGELOG`、`RELEASES`、`HISTORY`、`NEWS` 开头，不区分大小写）时必须指向该文件；两样都没有才允许回退；`status --json` 的 `quiz_sources` 列出每题允许的独立来源和是否允许回退；
  - 第 2 题：`.agent-ready/profile.json`；
  - 第 3、5 题：`authority.source` 或 `knowledge` 指向的原文（profile 带 `#小节` 时按小节精确匹配，即使该文件同时在必读里也照常判 `independent`）；
  - 第 4 题：`ledger`。
- **回退**：只有这个仓库没有这一题的独立来源时才允许。例如既没有标签也没有发布记录文件，或者还没有结果账。回退的 `judge_source` 要指向必读文件，报告里会注明哪几题是回退。

过闸规则和以前一样：第 3、4 题答对，总分至少 4/5，`bytes_read` 等于必读文件的总字节，`judge_model` 不能空。

**旧格式**（没有 `rev`）照旧能读，`status` 不会报错。但三项新字段按缺失处理，每一题都按答错算，测验不通过，说明里会提示按 rev 2 重做。这样兼容的原因有三条：

- 旧文件没有原文摘录，证明不了新会话真的从必读文件里读到了答案；
- 旧文件也没写判题用的是不是独立来源；
- 测验很便宜，快照一变本来就要重做。

## v2.0 不给“被证实”档

- 七问最高到“在用”，注入结果不会让任何一问升档。
- 注入（`verify --inject`）是实验功能，只报告、不计档：`status` 的“注入（实验，v2.0 不计档）”一节列出每条缺陷样本的结果，“注入未拦住”照样作为发现列出。
- 原因：被引用的 verify 收据和手工标注 JSON，可以被对状态目录有写权限的人改动，以隐藏负面发现。v2.1 用会话日志和 git 交叉核对之后恢复（规格 §9，见 [docs/v2/REVIEW_LOG.md](docs/v2/REVIEW_LOG.md)）。

## 威胁模型

- 收据和日志放在仓库外的状态目录里。对这个目录有写权限的人，可以整体伪造一套自洽的日志、补丁日志和哈希。
- v2.0 防的是三类问题：不一致的改动；失效或缺失的证据；工具自己的误判。不防整体伪造。
  - 每次使用注入收据，工具都从证据重新推出全部结论字段：`outcome`、`na_kind`、`na_evidence`、`construction.outcome`、`prefix.construction.outcome`；
  - 证据包括手工标注的依据、现行版本的证据、工具自己写的补丁日志、修复前产品的 setup 和 judge 日志，以及清理结果；
  - 存下的值必须逐个相等，收据里也不能有这份清单以外的结论字段，否则作废；
  - 收据作废，不会让证据推出的“注入未拦住”消失。“注入未拦住”直接从工具写的修复前运行文件里找，收据 JSON 的任何字段都藏不住它；
  - 收据的每个键分成四类（`verify.LEDGER_KEYS` 从账本重推、`EVIDENCE_KEYS` 绑在工具写的文件里、结论字段、`META_KEYS` 元数据），四类以外的键一律作废。每段运行的命令、退出码、是否超时和“这是谁的运行”（缺陷、用例、提交、快照、裁判、所引的 verify 收据）都写在受哈希保护的日志头里，构造和清理结果写在工具的 JSON 文件里；某段运行有没有，由文件在不在决定。
- 副本上的 git 操作（clone、checkout、撤回补丁、diff）都用同一份隔离配置：不读系统和用户配置，不转换换行和空白，`.git/info/attributes` 关掉换行转换和过滤器。检出的字节和对象库里的一致。
- 防整体伪造放到 v2.1：用会话日志和 git 交叉核对结果账（规格 §9）。

## 已知限制（v2.0）

r13 窄核对查出、v2.0 不修的问题，因为“被证实”档已经关闭，它们不再能让档位上升：

- 被引用的 verify 收据里的自报结论（例如 `evidence.ok`）改成 false，“注入未拦住”会消失；同快照另有有效 verify 收据时，手工标注不适用会被放行。
- 被引用的 verify 收据的 `setup.exit_code` 和日志头不一致时，回读仍然接受；它的 `run` 改指旧提交的真实日志（哈希照旧）也能通过回读。回读没有核对那份 setup 日志头和 judge 运行的身份。
- 把缺陷 A 的手工标注 JSON 复制成缺陷 B 的，账本字段改成 B 的，保留只适用于 A 的依据和原哈希，回读照样接受，B 不用运行就顺延；`by`、`na_reason` 单独改成别的文字，也继续显示有效。标注人、理由、依据和缺陷身份没有绑在一起。
- （中级加固）`environment`、`judge`、手工 `evidence` 这几处会接受清单以外的嵌套键；`safe_in_copy` 改成 false 也能通过回读。实测这几处不改结论。

读到字段类型不对的收据（例如 `created_ns` 是字符串）时，不会崩溃：这张收据按作废处理，原因列在 `status` 的“收据问题”里。

## 已知前提

- 状态根（`${XDG_STATE_HOME:-~/.local/state}/agent-ready/<仓库标识>/`）本身用普通的 `mkdir -p` 建，之后才按描述符核对它的真实位置；子目录（receipts、entropy、pilot）的创建和改权限都通过已核验的父目录描述符完成。
- 写入目录的真实位置靠 macOS 的 `F_GETPATH` 或 Linux 的 `/proc/self/fd` 复核；两者都没有的平台退回 `os.path.realpath` 加 dev/ino 对比，挡不住核对之后的并发目录移动。
- 追加和截断写入前核对目标文件的 dev/ino 和链接数（必须只有一个名字）；硬链接别名会被拒绝。
- Markdown 块识别器（对齐单、出处小节、授权、交付说明共用）只认代码围栏（```、~~~）、四空格缩进的代码块和引用（`>`），其中的内容一律不算；不处理 setext 标题（下划线式的 `===`、`---` 标题）和 HTML 块。“列表里缩进四格的是续行、不是代码”靠的是“上一个非空行是列表项或列表续行”这条近似；引用的懒续行遇到标题、围栏、列表项或表格行就结束。

## 开发检查

```sh
python3 -m unittest discover -s tests -v
```

测试只用标准库 `unittest`，临时仓库建在系统临时目录下（设 `TMPDIR` 可以换位置），测完删除。跳过不算通过。

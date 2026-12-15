# MyWorkflow · Herdr 四角色协同开发

**Windows · PowerShell · Python · Herdr Desktop / TUI · v2.1**

**让模型做判断，让本地脚本负责排队、等待和核对报告。** MyWorkflow 把 Antigravity CLI、Codex CLI 和 Claude Code 接入同一个 Herdr 工作区。你把需求交给 Neon，审批方案后就能跟踪分工、执行进度和验收证据。

[协作架构](#协作架构) · [Matt 的工作流](#从澄清需求到逐票验收) · [统一管理 Skills](#统一管理-skills) · [节省 Token](#怎样节省-token) · [快速启动](#快速启动) · [六种工作流](#六种工作流) · [监控](#监控和调度) · [命令速查](agent-team-help.txt)

| 你要做的事 | 团队如何配合 |
| --- | --- |
| “这个模块为什么这样设计？” | **Explore** 由 Neon 只读探索，不启动实现、验证和审查轮次 |
| “修复一个可以独立复现的小问题。” | **Fast** 在批准后让 Claude 实现，Hydrogen 独立验证 |
| “导出功能要同时改接口、权限和页面。” | **Full** 先澄清权限边界、预审规格、拆出依赖关系，批准后逐票交付 |

## 协作架构

![Full 工作流。Neon 规划，Codex 预审，用户批准后由 Claude 和 Hydrogen 按票据风险互换实现与验证职责，全部通过后交给 Codex 审查。](docs/full-workflow.svg)

**谁决定下一步？** Neon 检查影响范围并提供风险标记，用户决定是否批准，调度器根据当前阶段、票据依赖和执行者身份判断能否派发。即便某个窗格已经空闲，缺少本轮有效报告时，流程也不会自动通过。

四个会话可以单独交互。直接在某个窗格提问，不会自动推进调度器的阶段。需要审批、交接和验收记录时，从 Neon 开始。

| 窗格位置 | Agent 名称 | CLI | 职责与写权限 |
| --- | --- | --- | --- |
| 左上 | `neon` | `agy` (Neon) | 总控编排 + 方案制定（写 `.herdr-flow/`，不改业务/测试代码） |
| 右上 | `hydrogen` | `agy` (Hydrogen) | 普通和高风险票的业务实现，或独立验证 DS 的实现 |
| 左下 | `codex-reviewer` | `codex` | 架构预审、诊断、双轴审查、协商与本地绘图，业务代码只读 |
| 右下 | `claude-tester` | `claude` | DS 负责独立测试、日志分析、按需 Advisor，并实现低风险小票 |

## 从澄清需求到逐票验收

本项目把 [Matt Pocock 的 Skills](https://github.com/mattpocock/skills) 中的需求追问、领域建模、规格编写、拆票和测试方法分配到不同角色。**Skills 指导每一步怎么做，MyWorkflow 负责谁来做、要交付什么、什么时候可以继续。** 下表是本仓库的 Full 编排。外部技能包需要另外安装，图表和网页测试按需加入。

以“允许团队成员导出订单 CSV”为例。真正影响实现的是几个容易漏掉的问题：普通成员能导出谁的订单？导出的字段是否包含手机号？没有可导出数据时，接口和页面各自会发生什么？

| 阶段 | 角色与主要 Skill | 这一步要解决的问题 | 留给下一步的材料 |
| --- | --- | --- | --- |
| 需求澄清 `GRILL` | Neon · `grill-with-docs`、`grilling`、`domain-modeling` | 对照仓库术语表和架构决策记录，问清“团队成员”和“可见订单”的定义 | `requirements.md` 记录决定与未解风险 |
| 编写规格 `TO_SPEC` | Neon · `to-spec` | 把“不能越权”写成可复现的请求、预期响应和排除项 | `plan.md` 含接口约定和验收条件 |
| 规格预审 `SPEC` | Codex · `code-review`、`codebase-design`、`domain-modeling` | 直接访问导出接口是否也受权限限制？现有接口能否满足约定？ | `spec-review.md`。要求修订时回到规格阶段 |
| 可选设计 `DESIGN` | Codex · `drawio-diagram` | 权限在哪一层判断，哪些数据能进入文件？ | 可编辑的权限图、设计报告 |
| 拆票 `TICKETS` | Neon · `to-tickets` | 哪部分能独立验证，哪张票要等待前置能力？ | `tickets.json` 含依赖、风险、规模和验收条件 |
| 用户审批 | Neon 汇总，用户确认 | 是否接受范围、设计、分工和验收标准？ | 审批绑定当次材料。已审内容变化后须重新预审和批准 |
| 实现 `GREEN` | Hydrogen 或 Claude · `implement`、`tdd` | 完成当前票，说明改动、测试和遗留风险 | `exec-summary.md` |
| 独立验证 `VERIFY` | 另一角色 · `tdd`、`domain-modeling` | 用独立证据逐条检验验收条件，网页票按本机环境加入 `ego-browser` 或 `webapp-testing`，可同时使用 | `test-report.md` 含每条 `AC` 的结果和证据 |
| 最终审查 `REVIEW` | Codex · `code-review` | 分开检查工程质量与需求覆盖，防止只看测试结果漏掉权限缺口 | `review.md`。有图时再执行 `CALIBRATE` 校准交付图 |

### 两张票如何交接

假设用户已确认“只能导出本团队订单，文件中不含手机号”。Neon 把改动拆成两张有依赖的票。

| 票据 | 实现 → 验证 | 验收证据示例 |
| --- | --- | --- |
| A · 导出接口，高风险 | Hydrogen → Claude | 用两个团队的测试数据调用接口，核对返回的订单 ID 和 CSV 表头 |
| B · 空列表提示，低风险小票，依赖 A | Claude → Hydrogen | 通过页面验证空列表提示，加入可导出订单后提示消失 |

A 的实现者提交 `DONE` 后，独立验证者还要在报告中逐条给出证据。下面是**示例报告片段**，省略了运行编号和总状态。

```text
AC 1 PASS 以团队 A 身份请求导出，文件只含订单 A-01，未出现 B-01
AC 2 PASS 解析 CSV 表头，仅含订单号、日期和金额，不含手机号
```

[票据调度器](full_flow.py) 检查验收项的数量、编号、结论和证据格式。A 验证通过后，B 才可执行。若最终审查要求返工 A，依赖 A 的 B 也要重新验证。脚本负责检查报告结构，证据是否真的覆盖业务风险由验证者和审查者判断。

[Codex 的审查提示词](prompts/03-codex-reviewer.md) 要求分别给出**架构与规范**、**规格与验收**两份结论。即便代码结构清晰，跨团队数据泄露也会成为阻塞项。需要权衡的设计问题交给 Neon 讨论，轻微风格建议可标为 `NIT`，避免反复返工。

## 统一管理 Skills

打开 [team_skills.py](team_skills.py) 就能看到所有角色共用的 `MATRIX`。它以**阶段 → 角色 → 技能名称**记录分配规则。开发者可以在这里检查或调整某一步需要哪些能力，保留各 CLI 原有的技能目录。

1. **按角色查找。** 优先查当前 CLI 的技能目录，找不到时再查本机 Gemini、Claude、Codex 等备用目录。直接引用原包中的 `SKILL.md`，保留配套文件的相对路径。
2. **按阶段生成清单。** Neon 在规划阶段切换时更新清单。其他角色在受管分派前获得 `<role>.skills.json`，里面只有当前阶段需要的技能路径。必要技能缺失时，调度器会在发送提示前停止。
3. **限制无关技能。** AGY 和 Claude 的任务设置按角色限制无关技能调用，Codex 启动时请求省略技能描述。分派提示再指定本阶段应读取的文件。CLI 对这些设置的支持可能不同，清单本身不提供文件访问隔离。

同一个 Claude 会话在上面的两张票里承担不同职责。查看 `claude.skills.json` 就能看出分工变化。

| Claude 当前工作 | 本阶段的技能清单 |
| --- | --- |
| 验证 A 的接口行为 | `tdd`、`domain-modeling` |
| 实现 B 的页面提示 | `implement`、`tdd`、`codebase-design`、`domain-modeling` |
| 分析独立的日志问题 | `triage` |

### 网页验收

在 Full 的 `tickets.json` 中给需要浏览器验收的票设置 `"kind": "web"`。Standard、Direct、Fast 在审批前往 `plan.md` 单独写一行 `VERIFY: web`。同时写清测试地址、允许使用的测试数据和预期结果。普通代码任务沿用原清单。

浏览器技能跟随 `VERIFY`。Standard 和 Full 常规票由 DS 验收，Direct、Fast 和 Full 低风险小票由 Hydrogen 验收。调度器能找到 [Ego Lite](https://github.com/citrolabs/ego-lite) 的 `ego-browser` 命令和同名技能时，会把它加入验收清单。已安装的 `webapp-testing` 也会保留。缺少 Ego Lite 时沿用 `webapp-testing`，两者都不可用时停止网页验收派发。

验收者先运行相关 Playwright 回归脚本，再用 Ego Lite 在任务 Space 内批量执行探索性检查。仅在数据隔离时并行，逐条记录精简证据，失败时再看详情。若浏览器启动失败，使用已有脚本或清单中的备用技能完成检查，无法覆盖的必验项记录为 `BLOCKED`。调度器负责分配技能，具体浏览器操作由验收者执行。

用这三条命令区分“角色需要什么”“本机装了什么”“实际从哪里加载”。

```powershell
.\agent-team.ps1 -Skills -Agent claude
.\agent-team.ps1 -Skills -Installed -Agent claude
.\agent-team.ps1 -Skills -CheckSkills -Agent claude
```

`native` 表示在角色自己的目录找到，`fallback` 表示引用备用目录，`MISSING` 表示未解析到有效文件。完整检查会覆盖网页测试等可选场景。某个可选技能缺失会让检查命令返回非零，实际派发仅检查当次所需技能。

## 怎样节省 Token

优先减少重复请求和无关上下文。下面的轮次数指**首次成功路径上由调度器发给其他角色的阶段数**，不含 Neon 自己的规划、启动简报、返工或一个阶段内部的多次模型调用。

| 场景 | 派发阶段 | 次数 |
| --- | --- | ---: |
| Explore 只读探索 | Neon 自行处理 | 0 |
| Direct 小改动 | LIGHT → VERIFY | 2 |
| Fast 独立小票 | GREEN → VERIFY | 2 |
| Standard 常规开发 | RED → GREEN → VERIFY → REVIEW | 4 |
| Full 两张票，无图 | SPEC → 两轮 GREEN 与 VERIFY → REVIEW | 6 |

**例子：执行者跑测试需要 10 分钟，Neon 怎么等？** [分派脚本](dispatch-agent.ps1) 把等待交给本地程序。程序检查终端状态和报告，Neon 无需每隔几十秒请求模型读一次屏幕。超时后使用 [wait-agent.ps1](wait-agent.ps1) 和原运行编号续等，避免重复发送任务。等待循环本身不调用模型，执行者的工作仍然消耗 Token。

| 其他节省点 | 具体做法 |
| --- | --- |
| 缩短交接提示 | 只传任务、票号、文件路径和预期报告。接收者按需读取规格与验收条件，减少整段对话的重复粘贴 |
| 按需读取技能 | 给验证者提供测试相关技能，绘图和实现说明留给对应阶段。读取文件的内容仍会进入上下文 |
| 限制重复审查 | 返工复审聚焦增量差异和上轮问题，修复最多三次、讨论最多两轮。达到上限后交由人判断 |
| 保留可恢复的进度 | 高占用时写检查点和交接摘要。压缩本身可能消耗额度，详见[上下文保护](#上下文保护) |

**如何确认有没有省下来？** 用 `-Usage` 查看每个角色的输入、输出和缓存，用 `-History` 比较同类任务的首次通过率、耗时和返工次数。比较时尽量保持任务规模、模型和验收标准一致。阶段数只能说明省去了哪些派发，无法直接换算成固定的 Token 节省比例。

## 快速启动

> [!WARNING]
> **只在可信项目和受控环境中启动。** 两种启动脚本都给 AGY 传入 `--dangerously-skip-permissions`，给 Codex 传入 `--dangerously-bypass-approvals-and-sandbox`。工作流审批用于约束调度顺序，角色写权限由提示词和流程约定。它们不能阻止 CLI 访问本机文件。建议先在可丢弃的测试项目中试用，启动前检查脚本、项目指令和本地工具权限。

### 1. 准备环境

| 组件 | 用途与检查方式 |
| --- | --- |
| Windows、PowerShell 7、Python 3.14、Git | 本项目的开发环境。Python 代码使用标准库，无需安装 pip 包或构建 |
| Herdr 0.9.5 | TUI 使用 `herdr`，Desktop 使用 `hc` 和运行中的 Herdr Desktop。两个界面使用独立的后台连接 |
| Antigravity CLI、Codex CLI、Claude Code | 确认 `agy`、`codex`、`claude` 可执行，分别完成登录、模型配置和 Herdr Hook 配置 |
| 本地 Skills | 仓库附带角色提示词，外部技能包需另行准备。按下方命令检查实际可用路径 |
| 可选组件 | Draw.io Desktop 用于导出 SVG，CC Switch 用于读取可匹配的本地网关费用 |

Claude 角色的目标模型是 DeepSeek V4.1 Flash（下文简称 DS）。实际路由由你的 Claude Code 环境决定。仓库不包含账号、密钥或网关配置。仅运行本地测试、阅读帮助时无需启动四个会话。

### 2. 克隆并检查

在 PowerShell 中执行以下命令。后文的 `agent-team` 是当前 PowerShell 会话中的别名，新开终端时可重新设置，或直接在仓库目录运行 `.\agent-team.ps1`。

```powershell
git clone https://github.com/TheWham/myworkflow.git
Set-Location .\myworkflow
$team = (Resolve-Path .\agent-team.ps1).Path
Set-Alias -Name agent-team -Value $team -Scope Local

agent-team -Help
python -m unittest -q
Get-Command python, git, herdr, agy, codex, claude
herdr integration status
agent-team -Skills -CheckSkills
```

检查 `antigravity-cli`、`codex` 和 `claude` 三种集成。Desktop 用户再执行 `Get-Command hc`。若技能检查出现 `MISSING`，按角色与阶段找到缺少的 `SKILL.md`。先补齐计划使用的阶段所需技能，再运行对应任务。

### 3. 建立一个演示任务

下面的示例创建临时 Git 项目。默认用 TUI 启动，另开终端运行 `herdr` 进入工作区。若使用 Desktop，先打开 Herdr Desktop，再去掉启动命令里的 `-Tui`。同一任务只启动一次。

```powershell
$demo = Join-Path $env:TEMP ("herdr-demo-" + [guid]::NewGuid().ToString("N"))
git init $demo
Set-Content -LiteralPath (Join-Path $demo '.gitignore') -Value '.herdr-flow/'
Set-Content -LiteralPath (Join-Path $demo 'README.md') -Value '# Demo'
$task = @{ ProjectPath = $demo; TaskId = 'smoke-test' }
& $team @task -Tui
& $team -List
& $team @task -Monitor
```

启动会调用本地模型 CLI，首次简报和后续交互可能消耗额度。只想检查窗口布局时，可在启动命令后加 `-SkipKickoff` 跳过 Neon 简报。在真实项目中，也请将 `.herdr-flow/` 加入目标项目的 `.gitignore`。

### 4. 走完一次小改动

向 Neon 输入下面的需求。

> 给 README.md 增加一节“如何运行测试”，包含命令 python -m unittest -q。只修改这个文件。先给出计划和可验证的验收条件，等我批准后再执行。

1. 查看 Neon 选定的模式、分工和 `.herdr-flow/smoke-test/plan.md`。如果进入 Full，还要查看规格预审和票据。
2. 确认范围后，在 Neon 窗口回复“批准，开始执行”。如果需要改方案，先说明要调整的内容。
3. 在原 PowerShell 窗口检查任务状态和实际文件。按角色查看执行与验证报告，确认验收条件逐项满足。

```powershell
& $team @task -Workflow
& $team @task -Report
Get-Content (Join-Path $demo 'README.md')
Get-ChildItem (Join-Path $demo '.herdr-flow/smoke-test/rounds') -Recurse
```

### 方式 A：在当前项目目录直接启动（单任务串行）

```powershell
& $team -Tui `
    -ProjectPath "D:\path\to\your-repo" `
    -TaskId "feat-login" `
    -NeonModel "<你的Neon模型名>" `
    -HydrogenModel "<你的Hydrogen模型名>"
```

> 省略参数时默认使用 Gemini 4 Neon (Medium) 和 Gemini 4 Hydrogen (High)。如果 `-NeonModel` / `-HydrogenModel` 留空，则会用 `agy` CLI 默认模型启动（传参时脚本会自动透传 `--model <名>`；也可以启动后在窗格里手动切换模型）。

### 方式 B：用 Herdr 原生 Git Worktree 隔离启动

```powershell
& $team -Tui `
    -ProjectPath "D:\path\to\your-repo" `
    -WorktreeBranch "feat/login" `
    -BaseRef "main"
```

## 监控和调度

下列命令用于已经启动的团队。请将路径和编号换成启动结果中的实际值。

使用 PowerShell 7、Python 3.14 标准库，以及已安装的 Herdr、hc 和三种模型 CLI。启动脚本沿用本机 CLI 的权限参数，仅在可信项目启动。登录、目录信任和人工审批由本人处理。脚本沿用 Claude Code 的本机网关路由，目标为 DS V4.1 Flash。只有准确关联的网关记录才能证明实际模型。出现 `verify_model_route` 时检查路由。套件不修改全局设置或网关数据库。

```powershell
$team = (Resolve-Path .\agent-team.ps1).Path
$task = @{ ProjectPath = 'D:\path\to\your-repo'; TaskId = 'feat-login' }
& $team @task -Health
& $team @task -Monitor           # 显示一次快照后返回，兼容 -Once
& $team @task -Monitor -Watch    # 每两秒刷新，Ctrl+C 退出面板
& $team @task -RefreshQuota      # 手动查询一次 AGY 额度，即使已暂停也会重试
& $team @task -Monitor -Agent hydrogen
& $team @task -Usage
& $team @task -Workflow
& $team @task -Incidents
& $team @task -Report
& $team -History
```

为每个团队使用新 TaskId。Worktree 启动后用输出中的实际工作目录查询。未指定任务时优先选择当前项目最新团队，在其他目录可查看最近启动的团队。多个团队同时运行时请显式传入项目和任务。角色详情接受 neon、hydrogen、codex、claude。

默认隐藏启动本地观察进程，约每两秒采集一次。Desktop 订阅 hc 事件，TUI 读取 Hook 会话和窗格状态。先用 `-Health` 核对四个角色，再运行 `& $team @task -EnableRecovery` 开启后台续等。事件断线自动退避重连。运行中三分钟无变化进入观察，十分钟给出只读诊断。长测试可能没有可见输出，诊断不会停止或重启任何 Agent。用 `-StopMonitor` 停止监听，`-StartMonitor` 恢复。新任务启动时加 `-NoMonitor` 跳过状态栏组合、常驻采集和自动压缩，保留路由、审批与交付检查。

面板读取后台最近一次采集的数据。绿色表示正常，黄色提示等待或需要关注，红色表示阻塞或高风险。短横线表示暂无数据。设置 `$env:NO_COLOR = '1'` 可关闭颜色，重定向输出时自动使用纯文本。用 `-Health` 查看原始指标，`-Tickets` 查看工单明细。

`-Monitor` 和 `-Usage` 也从本机 Codex 最近会话的 token_count 读取账户额度，按实际窗口显示 5 小时和每周剩余量。仅检查最近 8 个日期目录中最新的 8 份日志末尾各 1 MiB。切换账号后可能仍显示上个账号的快照，超过 5 分钟或过重置时间标为过期。其他会话的 Token 和费用不计入任务。Codex 优先显示会话模型，未绑定时显示默认配置。Claude 的 DS V4.1 Flash 是目标模型，以匹配的网关记录为准。

USD 优先显示匹配的网关金额，`~` 表示估算。缺少账单时，面板根据任务 Token 和所示模型给出标准 API 参考价，不计入费用历史。按 [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra) 和 [DeepSeek Flash](https://api-docs.deepseek.com/quick_start/pricing) 价格计算。累计输入无法区分单次长上下文、缓存保留时长或峰谷时段时显示范围。订阅实际扣费以服务商账单为准。

Neon 和 Hydrogen 使用启动配置中的模型名称，按 [Gemini 4 标准 API 费率](https://aistudio.google.com/docs/pricing) 对已采样的非缓存输入、缓存读取和输出分别估价。若在窗格内手动切换模型，启动配置可能与实际模型不同。角色表的 USD 列直接显示金额或估算范围，部分网关金额用 `+` 标识。

## 六种工作流

Neon 在任务项目中调用 `& $team @task -Route Auto`，按实际情况加下列参数。分类基于输入的风险标记，Neon 必须先检查影响范围。也可用 `-Route Full` 等显式指定。

| 条件 | 模式 | 依赖顺序 |
| --- | --- | --- |
| 权限、资金、数据完整性、迁移、重大架构用 -HighRisk，跨模块用 -CrossModule | Full | 见下方 Full 流程 |
| -ExploreOnly | Explore | Neon 只读探索 |
| -Uncertain | Debug | Codex DEBUG，诊断后重新选路 |
| -Small -Verifiable | Direct | 人工批准 → DS LIGHT → Hydrogen VERIFY |
| 再加 -Independent | Fast | 人工批准 → DS GREEN → Hydrogen VERIFY |
| 其余 | Standard | 人工批准 → RED → GREEN → VERIFY → REVIEW |

方案定稿时移除 plan.md 的 DRAFT 标记。收到用户明确批准后才执行 `& $team @task -Approve`，审批绑定方案内容摘要。方案变更需重新批准，Full 需要重新预审。Full 每票独立验证通过后自动推进，旧 `-NextSlice` 不再推进。失败分诊后最多修复三次，DISCUSS 最多两轮。任务未结时通过 `-Workflow` 查看阻塞、下一阶段和执行 ID。需要人工介入时，确认旧分派已终止后，才可用 `-Abandon <id>` 关闭本地记录。该操作不会中断进程或重派任务。

### Standard 的协作顺序

以普通功能改动为例，先让测试角色写出能复现问题的用例，再让实现角色修改代码。独立验证通过后，Codex 结合变更和测试证据给出审查结论。

```mermaid
flowchart TD
    A["向 Neon 描述需求"] --> B["选择模式并准备方案"]
    B --> C{"用户批准方案？"}
    C -->|需要调整| B
    C -->|批准 Standard| D["Claude · RED 编写失败用例"]
    D --> E["Hydrogen · GREEN 实现功能"]
    E --> F["Claude · VERIFY 独立验证"]
    F -->|通过| G["Codex · REVIEW 审查"]
    F -->|失败| H["Neon 分析失败原因"]
    G -->|要求修改| H
    H -->|在返工上限内| E
    G -->|通过| I["查看报告与变更"]
```

### Full 的一次审批

Neon 依次执行下表的本地命令和分派。命令前加 `& $team @task`，分派时使用 state.json 中的 dispatch_script。规划文件均保存在本次任务目录，禁止自动提交、发布到工单系统或上传项目数据。

| 步骤 | 操作和产物 |
| --- | --- |
| 需求 | `-Route Full` 后 Neon 读取 neon.skills.json，按 /grill-with-docs 澄清并写 requirements.md，运行 `-CompleteStage GRILL` |
| 规格 | 按新清单执行 /to-spec，将完整规格和测试边界写入 plan.md，运行 `-CompleteStage TO_SPEC`，按需加 `-DiagramTypes "architecture,sequence"` |
| 预审 | Codex SPEC 写 spec-review.md。REVISE_SPEC 返回 TO_SPEC。NEEDS_DISCUSSION 时 Neon 写 neon-response.md，Codex DISCUSS 达成共识后重新预审 |
| 设计 | 仅有图表需求时分派 Codex DESIGN，写 diagram-design.md 和 diagrams/design 中的源文件 |
| 拆票 | Neon 按 /to-tickets 写 tickets.json，运行 `-CompleteStage TICKETS`。查看 `-Tickets`，向用户展示规格、预审结论、设计、分工和验收标准，停下等待明确批准 |
| 执行 | `-Approve` 绑定本次需求、规格、设计与票据。逐票分派 GREEN 执行 /implement，再 VERIFY 独立验证。两者都可加 `-TicketId A`。已审内容变化时用 `-Route Full` 重新规划和审批 |
| 交付 | 全部通过后 Codex REVIEW 执行 /code-review。多票审查返工需在 GREEN 指定 `-TicketId`，重新验证受影响的依赖链。需要绘图时最后分派 CALIBRATE，对照实际代码写 diagram-final.md 和 diagrams/final 中的交付稿 |

tickets.json 为非空数组。每票需有唯一 id、risk（low、normal、high）、size（small、medium、large）、depends 和非空 acceptance。kind 可选 code 或 web。低风险小票由 DS 实现、Hydrogen 验证，其余反向分工。调度器拒绝未知依赖、环、越权和跳步。验证报告按顺序逐条写 `AC 1 PASS 命令和证据` 或 `AC 2 FAIL 实际结果`，总结果须与各项一致。

```json
[
  {"id":"A","risk":"low","size":"small","depends":[],"acceptance":["空列表显示引导文案"],"kind":"web"},
  {"id":"B","risk":"normal","size":"medium","depends":["A"],"acceptance":["新增记录后隐藏引导文案"]}
]
```

可选图表类型为 architecture（架构）、flow（业务流程）、sequence（时序）、er（实体关系）、permissions（权限）。Codex 生成自包含、未压缩的 UTF-8 Draw.io XML。调度器检查可编辑节点并调用本机 Draw.io 导出 SVG。缺少工具或导出失败会保留源文件并提示。用 `agent-team -Diagrams` 查看文件，`agent-team -Diagrams -Open` 打开本地目录。

### 交付协议

按 state.json 的 dispatch_script 和实际名称分派。示例为已批准的 Direct 任务。

```powershell
$dir = Join-Path $task.ProjectPath ".herdr-flow/$($task.TaskId)"
$state = Get-Content "$dir/state.json" -Raw | ConvertFrom-Json
$argsForReport = @{ Agent = $state.agents.claude.name; ExpectedFile = "$dir/exec-summary.md" }
& $state.dispatch_script @argsForReport -Stage LIGHT -Prompt "Read '$($state.prompts_dir)/04-claude-tester.md' and '$dir/plan.md'. MODE: LIGHT"
# 仅在需要续等时运行，使用分派返回的 id
& (Join-Path (Split-Path $team) 'wait-agent.ps1') @argsForReport -RunId '<id>' -Runtime desktop
```

RED、VERIFY 使用 test-report.md，GREEN 和 LIGHT 使用 exec-summary.md。SPEC、REVIEW、DISCUSS 分别使用 spec-review.md、review.md、review-discussion.md。DEBUG 用 diagnosis.md，LOG 用 log-analysis.md。每份报告单独成行写入 RUN_ID、唯一 STATUS、实质证据和末行 END_RUN。两处 ID 必须匹配本次分派。调度器还检查原文件基线、终端身份、轮次递增及 idle/done。仅正向结果返回退出码 0，负向结果会记录分诊状态。未指定 ExpectedFile 只适合临时命令，不能推进工作流。超时、输出缺失和权限阻塞时不要重复发送。终端原文留在本地窗格。

Standard 需要并行时，先启动带 `-Parallel` 的 VERIFY，再启动带同一开关的 REVIEW，期间禁止改代码和测试。Git 快照覆盖已跟踪文件和未忽略的新文件，排除 .herdr-flow。可用 `& $team @task -Check @('python','-m','unittest')` 在项目中执行已知验证命令，记录退出码及快照是否变化。仅运行可信命令。

### 用量和复盘

- 上下文、累计输入/输出、最新及按输入量加权的缓存命中率、账户池和美元费用分列。AGY 按独立状态栏去重采样，可能漏掉两次刷新间的请求。Codex 使用 Hook 会话 ID 和增量 token_count，Desktop 首次分派时由 Codex 写入 codex.id。Claude 使用独立会话 ID 和增量 JSONL。Codex 输入已包含缓存，推理包含在输出内。Claude 和 AGY 输入加上缓存读取和创建。
- 后台监控只读本地额度缓存，继续采集 Token 和费用。打开 `-Monitor` 时按需调用一次 `agy usage --json`，成功后两分钟内复用缓存，失败后延长间隔。`-Watch` 后续刷新和 `-Usage` 只读本地数据。跨团队共享缓存，连续失败 3 次后暂停查询。用 `-RefreshQuota` 手动重试，成功后恢复按需查询。主动查询可能触发 AGY 自更新并短暂弹窗。重置时间使用上海时区。额度剩余提醒为 20%、10%、5%，提示有五分钟冷却。

### 上下文保护

查看 `agent-team -Context` 和 `agent-team -CompactionHistory`。按任务使用 `agent-team -DisableAutoCompact` 或 `agent-team -EnableAutoCompact`，默认开启。控制开关独立于业务续等。关闭自动压缩后仍更新检查点并执行 92% 保护。

| ctx | 动作 |
| --- | --- |
| 75% | 更新角色 checkpoint.json，记录审批、阶段、剩余工作和报告引用 |
| 85% | 准备角色 handoff.json。也可运行 `agent-team -Handoff -Agent hydrogen`，只写交接摘要 |
| 90% | 同一任务未结束时优先压缩。目标空闲、身份和指标有效且没有未结报告时提交一次 /compact |
| 92% | 阻止向该角色发起新分派，允许原任务继续和续等。等待占用恢复 |

手动压缩使用 `agent-team -Compact -Agent hydrogen`，需要实时监控。pending 期间不派新工作。相同会话出现更新的占用读数且下降至 90% 以下才标记 verified。阻塞、投递不明、身份变化或 180 秒内未验证时显示 confirm，先人工检查，明确确认后再手动重试。压缩不推进业务阶段，也不会自动切换会话或重启。切换与重启前须征得本人确认。关联任务可在同一项目启动时加 `-RelatedTaskId <旧编号>`，用旧摘要作为背景，审批独立。新任务省略此选项即使用干净上下文。

### 计费与历史

- 费用按请求或会话 ID 只读匹配 CC Switch。未匹配记录只列出查询窗口内的数量和已知正金额，不分摊。actual 为可匹配的正计费，estimated 为估算，? 为未知，stale 为过期。订阅额度不折现。可在用户目录 .herdr-team/rates.json 提供经核实的 JSON 数组，每项包含精确 model、version、verified=true、带时区的 from 和 until，以及每百万 Token 的美元费率 input、output、read、write。自定义费率缺失、过期或重叠时，不写入该项历史估算。
- 自动压缩可能消耗模型额度。仅在明确请求后用 Claude 分派 `-Stage ADVISOR -Incident <id> -ExpectedFile .../advice.md -Prompt 'Advisor'`，每任务最多一次。脚本只生成异常类别和角色摘要，诊断费用单列，无法计量留空。复杂根因交 Codex，策略争议交 Neon。
- 每个任务的 workflow.json、rounds/、events.jsonl、health.json 和 incidents.json 存放在 .herdr-flow 下。用户本地 .herdr-team/history.sqlite 保存跨任务统计，可用 HERDR_TEAM_HOME 隔离。按工作流统计首次通过、耗时、人工等待、成本、缓存与返工。至少 20 个有效样本才显示长期建议。用 `-Policy approve -Proposal <建议编号>` 或 `-Policy rollback -Proposal <建议编号>` 留下决策记录。不会自动改写脚本和永久策略。
- 验证用 `python -m unittest -v`。在独立测试项目分别启动 Desktop 和 TUI，用 `-List`、`-Health` 核对四个角色，检查 Neon 写好方案后等待批准。批准小任务，核对每轮归档及超时续等。

## 项目结构

| 文件 | 负责的工作 |
| --- | --- |
| [agent-team.ps1](agent-team.ps1) · [命令速查](agent-team-help.txt) | 解析参数、选择界面、查询监控和管理任务 |
| [start-herdr-team.ps1](start-herdr-team.ps1) · [start-desktop-team.ps1](start-desktop-team.ps1) | 创建工作区、布置四个终端、保存会话状态并发送首次简报 |
| [dispatch-agent.ps1](dispatch-agent.ps1) · [dispatch-desktop-agent.ps1](dispatch-desktop-agent.ps1) · [wait-agent.ps1](wait-agent.ps1) | 向指定角色派发工作、等待报告或继续等待已有执行 |
| [team.py](team.py) · [team-common.ps1](team-common.ps1) · [team_core.py](team_core.py) | 连接 PowerShell 与 Python，定位任务、展示面板、读写本地记录 |
| [scheduler.py](scheduler.py) · [full_flow.py](full_flow.py) | 自动选路、审批校验、票据依赖、分工、报告校验与返工 |
| [prompts/](prompts/) · [team_skills.py](team_skills.py) | 定义角色职责、可写范围、阶段技能和回退路径 |
| [watchdog.py](watchdog.py) · [telemetry.py](telemetry.py) · [context_guard.py](context_guard.py) | 后台观察、用量采集、异常记录、检查点与压缩保护 |
| [diagrams.py](diagrams.py) | 检查 Draw.io 源文件，调用本地程序导出 SVG |
| [test_team.py](test_team.py) · [test_workflow.py](test_workflow.py) | 验证调度、审批、上下文保护、计费与不同界面的交接 |

### 任务数据放在哪里

```text
目标项目/
└── .herdr-flow/<TaskId>/
    ├── state.json           # 工作目录、界面、终端身份与分派脚本
    ├── workflow.json        # 模式、审批、待执行阶段和执行记录
    ├── plan.md              # 本次方案
    ├── tickets.json         # Full 的票据、依赖和验收条件
    ├── rounds/              # 按执行轮次归档的报告
    ├── diagrams/            # 可选设计图与交付图
    ├── health.json          # 监控快照
    ├── incidents.json       # 异常及恢复状态
    └── events.jsonl         # 事件记录
```

文件按任务模式和执行进度生成。目录中可能含有项目路径、会话标识、方案和测试证据。分享日志前请脱敏。工作流记录保存在本机，各模型 CLI 仍会按各自的配置向服务商发送请求。

## 常见问题

| 现象 | 建议操作 |
| --- | --- |
| 找不到 `agent-team` | 在克隆目录运行 `.\agent-team.ps1 -Help`，或重新设置当前会话的别名 |
| TUI 里找不到 Desktop 的窗口 | 先运行 `agent-team -List`。TUI 用 `herdr` 查看，Desktop 用 `hc ls --table` 查看 |
| 角色停在启动页或权限提示 | 查看对应终端，手动完成登录或目录信任。确认终端已准备好后再输入需求 |
| 任务编号已存在 | 查旧任务时明确传入 `-ProjectPath` 与 `-TaskId`。启动新任务时换用新编号，或省略编号自动生成 |
| 报告已写入但任务没有推进 | 检查运行编号、报告末行、终端状态和完成序号。先用 `-Workflow` 查看原执行，再决定是否续等 |
| USD 显示短横线或额度已过期 | 查看 `-Health`，检查会话是否绑定、是否已有用量、模型是否可计价。额度快照与当前任务费用的统计范围不同 |
| 退出面板后仍有后台进程 | `Ctrl+C` 仅退出实时面板。工作流标记为完成且无进行中的派发时，监控器保存最后一次快照和历史后退出，保留四个角色。等待审批、空闲或 Legacy 模式不会触发完成。用 `-StopMonitor` 手动停止采集，重新规划后可用 `-StartMonitor` 恢复 |

## 测试与贡献

从仓库根目录运行以下本地检查。测试使用临时目录和模拟的终端响应，无需向四个真实模型分派任务。

```powershell
python -m unittest -v
.\agent-team.ps1 -Help
```

修改启动、分派或等待逻辑后，在独立测试项目中分别验证受影响的界面，确认审批前不进入实现，审批后生成本轮报告。提交前参阅 [AGENTS.md](AGENTS.md)，在 PR 中说明验证命令和结果，避免附带原始终端记录。

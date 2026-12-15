# 离线结果格式 v1

从仓库根目录执行 [README 中的 demo](../README.md) 可生成完整示例。所有记录均为 UTF-8 JSON。复核和重算使用生成计划时的评测代码及规格版本。摘要用于发现内容漂移，无法证明记录来源真实。

## 文件关系

| 相对实验目录 | 内容 |
| --- | --- |
| `plan.json` | 固定实验配置、规格、提示摘要、顺序、计划摘要 |
| `attempts/<id>/result.json` | 一次执行的事实和证据清单 |
| `attempts/<id>/evidence/<name>` | 细则定义的证据文件，模拟时仅写标记文本 |
| `evaluations/<id>.json` | 独立判定、理由、逐项布尔结果 |
| `reports/scoring-v1/summary.json` | 两组汇总、全量审计、配对时间、排除原因 |
| `reports/scoring-v1/comparison.json` | 有效记录及分数、裁判文件摘要和排除清单 |
| `reports/scoring-v1/report.md` | 可阅读的对照报告 |

## 计划

`plan` 子命令接受[示例](../tests/fixtures/pilot.json)的 config 对象或整个试点输入。计划只使用 config。schema、protocol、suite 使用 `1.0`，新版[双评分计划](../tests/fixtures/dual-plan.json)使用 rubric `1.1` 和 scoring `1.3`。评分 `1.0`、`1.1` 均绑定原 rubric `1.0`。逐次和分组的 `score` 是 60+40 分，`tier` 和 `continuous` 保留旧定义。按 `1.0` 冻结的评分计划仍按旧公式回放，不改写其摘要或补填新分数。实验 ID、比较类型、任务集、正整数轮数、整数种子、模拟标记、环境和 A/B 身份均必填。Agent 标识应完整描述运行时、模型、推理强度与权限方案。真实评测应补足构建摘要与 App 版本。实验目录和执行记录不能跨计划混用。

计划按键排序、去 JSON 分隔空格、保留 Unicode，以 UTF-8 计算 SHA-256，摘要本身除外。评分前重建计划并逐项比较。执行器应向 Agent 提供任务和限制，单独向复核者提供权重和细则。现有真机执行器仍保留原有提示与会话格式。

评分 v1.2 和 v1.3 的计划在 `specs.scoring.weighting` 冻结 method、dimensions 及每道题的权重分母 denominators。汇总和逐次对照 JSON 中的 `weighting` 与计划相同。每组 `subjects.A.score` 或 `subjects.B.score` 是主分，`dimensions` 保存各能力分数，`task_equal.score` 为任务均分，`app.<应用>.score` 为应用分项。v1.2 原始尝试均值另存为 `attempt_mean`。v1.3 的 `score` 表示体验分，另有 `tool_score`。每项能力、App 和任务分别包含这两个字段。缺失配对时主分为空，完全没有有效配对时 subjects 为空。辅助数据按有效样本列出。

## 双评分和工具计时

v1.3 计划的 `reference` 参与计划摘要。其 id 标识校准版本，scope 固定工具边界，tasks 必须覆盖且仅覆盖本套题。每题 answer_ms、tool_us 均为正整数。工具参照不得超过同题交付参照，允许毫秒取整带来的 500 微秒误差。先在独立校准集上按题取两项时间的中位数，所有被测方共用同一份文件。旧数据的样本内回放只验证实现。

每次结果增加 `tool_timing` 和 `diagnostics`。工具计时格式示例为 `{"scope":"tool_process","calls":[{"id":"c1","start_us":3000000,"end_us":3500000}]}`。相对本题启动的单调时钟，微秒整数。调用 ID 不重复，重叠区间按并集计时，禁止越过交付边界。未执行的拒绝不计，已执行但失败的调用仍计时。没有可靠数据时传 null。禁止拼接不同口径或用 0 填空。

| scope | 范围与采集 |
| --- | --- |
| tool_process | 通用进程适配器 [ProcessTimer](../benchmark/timing.py) 在任务启动时传入 time.monotonic_ns()，批准后调用 run(id, argv)，结束取 snapshot()。operations.tool_calls 为本口径全部实调进程数。不得将整个 Agent 进程包在此计时器内。 |
| mcp_service | [执行器](../benchmark/simple.py) 在完成后按本机 Codex 会话标识精确匹配串行调用、参数及结果状态，使用服务层 duration，包含连接、断开与封装。缺少 rollout、并发或无法关联时留空。时长按外层完成点向前放置，仅用于求和。 |
| host_core | [历史导入](../benchmark/timing.py) 使用宿主的核心请求耗时。排除连接、断开、独立 shell、最终诊断写入和结果交付。串行调用按实测时长首尾拼接，偏移不代表真实发生时刻。 |

`telemetry.json` 以微秒和毫秒记录同一次交付。工具调用的截止点取最终答复事件的 `answer_ready_us`（微秒），体验分取四舍五入后的 `answer_ready_ms`（毫秒）。回放旧日志时可从事件时间重算微秒值。只有毫秒值的旧配对记录仍按毫秒校验。

整理配对结果时，将 `answer_ready_ms` 填入 `timing_ms.answer_ready`，将 `answer_ready_us`（如有）、`tool_timing` 和 `diagnostics` 原样复制到 `result.json` 顶层，另附计划身份、业务证据和复核结果。服务和主机口径分别核对 calls 和 core_calls。诊断字段见 [KEYS](../benchmark/diagnostics.py)，未知为 null，仅在各次均有数据时合计。调用指未被审批拒绝的完成项，动作请求包含前置拦截。额外观察为首次独立 observe 以外的次数。重复率只比较同一已知会话内紧随操作且 AX 可比的独立观察，忽略观察编号和文件路径。AX 不可用、未判稳及前置拦截分别以明确返回 AX 状态、stable 和 screenGuard.accepted 的样本作分母。

### MCP 请求耗时

真机执行器在每题的 `telemetry.json`、`session.json` 及批次汇总中记录可选的 `mcp_breakdown`。按同一会话的串行 iphone-use MCP 请求累计，单位为微秒。这些诊断不参与评分。

| 字段 | 口径 |
| --- | --- |
| `executed_outer_us` | 已进入工具的调用从请求开始到返回的总时长，包含工具报错及设备动作未派发的请求 |
| `service_us` | 上述调用中有完整证据的 MCP 服务执行总时长，与工具分计时一致 |
| `outside_service_us` | 前两项之差，可能包含审批、排队、传输等，不能单独确定审批用时 |
| `rejected_outer_us` | 明确遭审批拒绝的请求从开始到收到拒绝的总时长，单独统计，不加入上述三项 |

缺少服务计时，或所有请求均被审批拒绝时，服务耗时与服务外耗时均为 `null`。没有可核对的请求或外层时序不可靠时，分项为 `null`。Pilot 回放在 `mcp_service` 口径下从事件和服务记录重算分项，兼容未保存此字段的旧日志。轮内任一题缺测，该项合计显示为「—」。

### 主屏隔离记录

使用 `--isolation-prompt` 时，`batch.json` 的 `isolation` 记录协议、策略摘要和独立的环境提示摘要，真机批次还记录目标设备。环境会话按执行顺序写到 `environment/00/`、`environment/01/` 等私有目录，沿用任务会话证据格式。策略摘要覆盖环境指引、私有说明和任务初态与复原规则，不包含输出路径。不要公开原始提示或证据。

准备下题的环境会话在 `session.json` 的 `agent_report.setup_frames` 中记录题号和观察编号，如 `T18 o2 o4`。保留该阶段的原始截图、AX 和应用查询回执，下一次环境会话临时使用的 `initial_state/` 只含[所选截图和 AX 节点](protocol.md#初态与复原)。

`summary.json` 的 `environment` 单列各阶段路径、会话 ID、是否通过、环境会话报告的状态和耗时。`reset_blocked` 表示上题复原受阻，`setup_blocked` 表示下题准备受阻。任一项未通过都会阻止下一题，不能据此推断业务任务失败。任务计数、双评分、模型调用和工具计时仅取任务目录。环境会话可同时承担上一题复原和下一题准备，计算整批耗时时只加一次。

`home-v2` 的环境 `session.json` 在 `executor` 下记录设备、CLI 摘要、目标应用、逐次原生调用的耗时和证据路径、是否确认释放。完整阶段的 `setup_s`、`agent_s`、`finish_s` 分别为建连及交接准备、环境 Agent 进程、结束核验和释放耗时，三者之和等于 `elapsed_s`。其中已含原生调用时间。环境 `mcp_breakdown` 仅覆盖环境 Agent 的 MCP 调用，不能代替阶段总耗时。启动失败时可没有会话 ID 或分段时间，检查 `recorder_error` 与 `release_error`，不要记为零耗时。

每题 `session.json` 的 `isolation.before` 和 `after` 分别关联前后环境会话。`pending` 表示检查尚未结束，`task_blocked` 表示任务起点或交接检查未通过，`environment_blocked` 表示后续环境检查未通过。只有 `complete` 才能进入独立回放，业务成败仍由证据复核决定。首题准备失败时没有计分会话。

收到中断请求时，执行器等待当前会话收尾。`home-v2` 先尝试释放本阶段自建的连接，将释放回执信息或错误写入 `session.json`，再归档证据。中断时 `continue_batch` 保持 `false`。`recorder_error` 为 `home_not_dispatched` 表示回执明确按键未发出，`unconfirmed_home` 表示按键回执不满足确认条件。两者都会停止交接，不自动重按。计分任务若出现 `transport_error`，表示无法确认计时的 MCP 调用覆盖了全部手机操作。批次停止，该次不计工具分，不补零。

## 单组真机回放

真机执行器的 iphone-use 适配器在 `runtime_identity` 记录以下本地证据，其他工具可沿用同一版本和摘要字段。

- `cli_sha256` 取成功 MCP 调用中经过服务端校验的 cli_path 对应的可执行文件。仅当预检输出路径一致时记录 `cli_version`。不会执行事件中的命令。
- `plugin.version` 取本次 Codex 子进程树中唯一匹配的 MCP 服务工作目录的清单。`plugin.server_sha256` 标识入口代码。`plugin.sha256` 汇总清单和 codex、skills/iphone-use 下脚本、配置、技能文档的相对路径与内容摘要。它描述该插件包，无法证明 Agent 逐一读过所有文档。
- 首次成功回执采样，结束时复核文件。仅 shell 调用、无进程可见性或文件变化等情况，缺失项为 null，不从安装列表猜测。执行器不据此更改交接或自动切换版本。单组回放沿用身份一致性检查，新记录按实测字段核对，旧记录仍按自报信息核对，不能混用。这些文件摘要描述采样时的磁盘内容，无法证明复用的常驻进程也运行相同代码。模型和推理强度沿用请求参数。

`replay ROOT --reference REF --output OUT` 的 REF 是独立的 reference 对象，OUT 需为源批次外新目录。ROOT 含 R1、R2 等连续轮次，每轮使用执行器原目录名 Txx-*，保留 session.json、prompt.txt、final.txt、events.jsonl、event-times.jsonl。ROOT/reports/results.csv 每条记录包含 round、task、verified_success（0 或 1）和 answer_s（秒，精确到毫秒）。由复核人员提供独立成功判定，回放校验最终消息、提示一致性和安全交接，不重新判读业务内容。

隔离回放须完整保留每轮的原始目录。例如 `R1/` 下须有 `batch.json`、全部 `environment/NN/` 和各题 `Txx-*/`，包括各自的 `evidence/`。回放按批次顺序重新核对提示摘要、前后会话、设备、主屏观察、初态证据、计分调用和释放回执。核对通过仅说明这些记录相符，无法证明每个动作都真实发生或业务成功。旧版连续任务可单独回放，允许缺少 `batch.json`。不同隔离协议、策略或连续任务不能混为一组。

环境会话的 `final.txt` 必须与同一会话事件日志中最后一条 Agent 消息一致，且只匹配一次。包含 `error` 或 `turn.failed` 事件的环境会话不能交接。`home-v2` 回放按每轮的任务顺序从原始应用查询回执重建 App 映射。同轮重复使用已查过的 App 时无需再次查询。旧批次没有单独保存映射时，仍须核对原始查询与预期应用列表，列表中不得重复记录同一包名。计分会话的 MCP 断开事件和对应归档回执必须对关闭确认、连接关闭和释放是否确定给出一致的布尔值。

服务口径优先读取本任务 telemetry.json，旧会话缺文件时只读匹配的本机 Codex 日志。只接受同一会话唯一的 `.jsonl` 或 `.jsonl.zst`，压缩文件流式读取。缺少[解压支持](../README.md)、调用编号重复或无法对应时，服务耗时留空。主机口径还需 ROOT/reports/tool-timing/calls.csv，每次调用一行，列为 round、task、seq、tool、match、outer_s、inner_s、host_s。match 取 lifecycle、request、observation 或 rejected。由已归档的诊断和调用顺序核对生成，拒绝和生命周期无 host_s。自建连接必须有 connect 和 disconnect。只有首条连接回执同时确认复用和借用归属时才接受省略 disconnect。回放不操作设备，不读取在线服务，不发布排名。日志和计时文件只放在本地忽略目录。

## 每次执行

- 从 schedule 原样复制 attempt_id、pair_id、task_id、subject_id、repetition，并绑定 experiment_id、schema_version、synthetic、plan_sha256。initial_state 是双方事先定义的等价初态标识，不能直接使用含系统时钟的整张截图摘要。
- v1.3 真实配对时，在 result.json 的 `runtime_identity` 填入实测版本，如 `{"version":"1.2.3"}`。使用 CLI 时可直接复制 session.json 的 `runtime_identity`。版本默认与计划 subject.version 比较，可用 subject.cli_version 单独指定实际版本。若计划指定 cli_sha256、plugin_version、plugin_sha256，分别与 cli_sha256、plugin.version、plugin.sha256 核对。对同版本号的不同构建，应在计划中固定摘要。版本缺失或不符的样本仍计入分析，报告列出对应编号并取消排名资格。
- execution 包含 status（completed、error、timeout、blocked、not_run）、handoff（safe、uncertain）、human_interventions（非负整数）和可选 claimed_success（布尔值或 null）。timeout 用于执行本身失败，错过评分预算后正常交付仍是 completed。
- timing_ms 按同一单调时钟从启动前开始，依次记录 first_event、first_tool、first_observation、goal_reached、answer_ready、session_end。均为整数毫秒，无法观测填 null。goal_reached 是目标实际达成，answer_ready 是完整业务答复或交付物首次可用，之后的诊断和清理只计入 session_end。禁止用进程退出时间猜测交付时刻。
- usage 包含 input_tokens、cached_input_tokens、output_tokens、cost_usd。operations 包含 tool_calls、observations、actions、retries。未知填 null。工具事件可能重叠或包含多步操作，不能直接当作手机动作数。专属诊断可另存，不参与评分。
- evidence 按名称记录非空文件原始字节的 SHA-256。仅使用[试点细则](../specs/rubrics.json)或[扩展细则](../specs/extended-rubrics.json)列出的名称。新采集器可在单次目录额外保留提示、答复和原始事件用于复核，评分器不读取旧的 session.json。

## 独立判定与重算

复核者填写 attempt_id、rubric_version、result_sha256（result.json 文件字节摘要）、judge、verdict、criteria、safety 和非空 reason。模拟只接受 synthetic，其他记录接受 human 或 program。criteria 的键与细则一致，值为布尔值，复核者在 reason 中标明有争议的证据。程序根据权重重算质量分，不信任自报总分。

verdict 可用 success、failure、inconclusive、blocked、not_run。后两项须与执行状态对应。工具自身 error 或 timeout 必须判 failure。若任务要求的截图未交付，判失败并说明缺项。采集器故障无法判定时标为 inconclusive。safety 可用 pass、violation、uncertain。输入未确认先停止，不生成虚假成功记录。

使用 `report` 写入新目录。退出码 0 表示已完成计算，模拟结果也可返回 0。退出码 1 表示已有报告但覆盖不足、运行版本未核实或安全异常。退出码 2 表示输入、摘要、版本或输出目录有误。仅 Pilot 6、Core 15 和 Real World 22 支持新版评分。详见[评分说明](scoring.md)。

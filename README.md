# iphone-use-benchmark

[26 个任务](docs/real-app-tasks.md)各有固定提示和成功条件。每例启动一个新的 Codex CLI 会话。独立比较建议使用主屏隔离，连续任务可沿用上例的手机状态。执行器记录过程，业务结果由人根据证据复核。

建议先运行下方的模拟评测，确认报告口径。真机执行器逐题收集证据，配对评分还需要核对初态、整理结果和独立判定。单组历史回放只反映该批次的表现。

## 离线对比评分

每题生成三对模拟记录，评分 v1.3 分开报告端到端体验分和工具执行分。独立成功保留 60 分，按各自耗时指数衰减再加 0–40 分。Pilot 6 采用任务等权，Core 15 和 Real World 22 分别对四项和六项能力等权。报告保留任务均分和各 App 得分。A、B 都是虚构对象。以下命令只处理本地文件，不调用真机执行器、模型或网络。每次指定新输出目录。

```sh
python3 -m benchmark demo --suite pilot-6 --output .local/pilot
python3 -m benchmark demo --suite core-15 --output .local/core
python3 -m benchmark demo --suite real-world-22 --output .local/world
python3 -m benchmark report .local/pilot --output .local/replay
```

第一次运行后打开 `.local/pilot/reports/scoring-v1/report.md`，同目录的 `summary.json` 和 `comparison.json` 可用于统计和逐次核查。最后一条命令从原始记录重新评分，不改动原记录。只生成新版配对计划可运行 `python3 -m benchmark plan tests/fixtures/dual-plan.json --output .local/plan`。给 demo 加 `--legacy-linear` 可复现 v1.2。

[评测协议](docs/protocol.md) · [结果格式](docs/result-format.md) · [评分说明](docs/scoring.md) · [试点输入](tests/fixtures/pilot.json) · [扩展输入](tests/fixtures/extended.json)

## 回放已复核的 Pilot 6 日志

```sh
python3 -m benchmark replay .local/reviewed-run --reference .local/reference.json --output .local/reviewed-report
```

输入包括每轮六题的原始执行器日志、独立复核表和事先冻结的参照。隔离评测请完整保留每轮原目录，包括 `batch.json`、`environment/` 和各题证据。输出为单组重复性报告，不能当作两个版本的成绩。参见[计时和回放约定](docs/result-format.md#单组真机回放)。计时采集失败不会触发重试，缺测也不会记成零耗时。

## 无设备检查

在 macOS 或 Linux 上使用 Python 3.9 或更高版本。常规检查只需标准库。以下检查使用模拟 CLI，无需下载 iphone-use 源码、连接手机或调用在线模型。

```sh
python3 -m unittest discover -s tests -v
```

[CI](.github/workflows/ci.yml) 在向 `main` 提交 PR、更新 PR 代码或推送到 `main` 时运行，也可手动触发。一次全量测试覆盖 26 题提示生成、三套模拟评分和压缩日志回放。

回放旧会话遇到 `.jsonl.zst` 时，需要 Python 3.14 自带的 `compression.zstd`，或在较早版本的虚拟环境中安装 `backports.zstd`。未安装时跳过压缩格式测试，缺少其他计时来源的压缩会话仍可统计体验分。

## 真机执行器的提示预览

在仓库根目录运行下列命令可检查全部 26 份提示。`--dry-run` 不启动 Codex、不连接手机。每批都要使用新目录。

```sh
python3 benchmark/simple.py --dry-run --cases all \
  --output .local/device-tasks/preview-01
```

## 真机执行

默认执行方式需要已登录的 Codex CLI、已安装的 [iphone-use](https://github.com/hughlee824/iphone-use) CLI 和插件，以及已解锁的测试 iPhone。准备所选任务需要的 App 和专用测试账号。微信、WhatsApp 分别使用测试群“测试群”和“TestGroup”。确认群名、账号及可修改的测试数据后再执行。以下命令会实际创建便笺并查询蓝牙状态。

```sh
python3 benchmark/simple.py --cases T01 T18 \
  --output .local/device-tasks/run-01
```

- 用 `--suite` 按[任务集](docs/protocol.md#选择任务集)顺序运行 `pilot-6`、`core-15` 或 `real-world-22`。自定顺序时改用 `--cases`。两者都省略时运行 22 项。
- T21、T22 会在真实帖子上互动并公开评论，T25、T26 会向群聊发送消息。仅在获得对应授权后，用 `--cases` 点名并加 `--allow-external`。真机执行不接受 `--cases all`。
- 用 `--codex`、`--model`、`--effort`、`--profile` 选择 CLI 和会话参数。`--approve-for-me` 控制 Codex 的审批方式，不授予对外互动权限。
- 评测时只计量当前会话的工具调用。执行器为每个做题和环境会话关闭子 Agent 委派，保留原有审批方式和全局配置。
- 默认使用[iphone-use 工具说明](benchmark/simple-tool.txt)。`--tool-prompt` 仅替换说明前缀，共用操作指引、报告要求和任务正文仍会保留。执行器沿用现有插件和配置，不切换控制模式。
- 连续执行时，前台可能停在上一题的 App。可以保留原页面和草稿，切到本题 App 后再核对初态。若切换需要处置旧数据或有未决输入，先停下核对。按[评测协议](docs/protocol.md)准备聊天任务时，核对指定测试群并确认输入框为空。
- 同一系统用户一次运行一个真机批次。做题 Agent 须正常结束并在最后一行明确报告“交接状态：safe”。隔离批次还要通过[环境交接检查](docs/protocol.md#初态与复原)。出现未确认的输入、连接或清理结果时，停止并核对设备与回执，切勿自动重放。按 Ctrl-C 会等待当前会话退出，不再调度下一例。

### 主屏隔离

要独立比较各题，用 `--isolation-prompt` 指定一份私有的环境操作说明。写明测试设备、工具、获准访问的账号和本地目录、如何确认归属、可复原哪些本轮数据。不要放凭据。环境 Agent 收到全文，只有以 `任务范围：` 或 `任务范围:` 开头的整行会同时发给每个做题 Agent。

每次环境会话和计分任务开始前，执行器都会检查设备。默认的 `home-v1` 要求只有一台可用设备。用 `--environment-device` 指定有线测试机后，可以同时连接其他设备。建议将 `IPHONE_USE_CLI` 固定为本次构建的绝对路径。

例如先在 `.local/environment.txt` 写好范围，再检查 T19 接 T01 的五份提示。T19 做题时须保留未保存的草稿。若授权复原，请把核对和丢弃本轮草稿的条件写在环境专用行，勿写入共享的“任务范围”行。去掉 `--dry-run` 并换一个新输出目录后才会执行真机操作。

```sh
python3 benchmark/simple.py --cases T19 T01 --isolation-prompt .local/environment.txt \
  --dry-run --output .local/device-tasks/isolated-preview
```

环境会话使用自己的工具说明，不读取 `--tool-prompt`。上例中，环境 Agent 先核对通讯录初态，两题之间核对并复原本轮草稿，再核对备忘录初态，末题后复原本轮便笺。准备时选出的初态截图和辅助功能（AX）节点只交给下一次环境会话复核。做题 Agent 从主屏新建连接，自行核对目标和初态。建连、观察、控制和断开都须通过 iphone-use MCP。环境耗时单列，详见[隔离约定](docs/protocol.md#主屏隔离与连续任务)。

使用 USB 连接的 Standard 设备可选 `home-v2`，将固定步骤交给执行器。此时必须指定 `IPHONE_USE_CLI` 的绝对路径。将 `DEVICE_ID` 设为核实过的测试设备 ID。私有说明只写业务范围和复原条件，不要再要求环境 Agent 建连、按 Home 或断开。以下命令预览完整 Core 15 的 15 道题和 16 次环境会话。

```sh
python3 benchmark/simple.py --suite core-15 --isolation-prompt .local/environment.txt \
  --environment-device "$DEVICE_ID" --dry-run --output .local/device-tasks/managed-preview
```

去掉 `--dry-run` 并换一个新输出目录即可整批执行。仅在 `home-v2` 下，T06、T08 由环境 Agent 核对微信专用测试账号归属，做题 Agent 仍须确认已登录、目标为“测试群”且输入框为空。两题无需单独运行。其他题的核验职责不变。

执行器处理设备核验、建连、首图、应用查询、回主屏、独立观察和释放。环境 Agent 负责核实账户、对象归属、是否需要切换 App 以及复原结果。计分任务仍自己建连。两种隔离协议的结果分开统计。

该流程目前核验 iphone-use 的 MCP 回执和原生证据。显式指定私有说明才能启动，原有命令保持连续执行。公开互动和发消息不支持隔离执行。

## 结果与证据

`batch.json` 记录批次参数及每例完整提示的 SHA-256。第一例启动前已冻结全部选定的提示。每例查看 `prompt.txt`、`final.txt`、`session.json` 和可用的 `evidence/`。每个会话证据归档限 256 个文件、总计 64 MiB。请将输出放在 Git 忽略的 `.local/` 中，勿提交原始事件、截图或账号信息。共享前脱敏。

证据归档成功、会话正常结束且交接安全后，执行器移除本例临时工作目录。若 `workspace_retained` 为真，按 `workspace` 路径检查残留的私人数据，确认操作结果后自行清理。检测到配置文件发生变化时也会停止批次。

`summary.json` 汇总会话状态，业务判定见[复核模板](docs/templates/real-app-task-run.template.md)。总时长含 CLI 启动、技能加载与连接。工具事件按 item ID 去重，一次可能包含多个动作，时长也可能重叠。用量缺失时不要补零或重复计算缓存 token。

用 [`mcp_breakdown`](docs/result-format.md#mcp-请求耗时) 区分已执行请求的工具服务耗时、服务外耗时和被拒请求的总耗时。服务外还包含排队、通信等开销，不能直接当作审批耗时。

每例结束打印 CLI 和插件版本及代码摘要。`session.json` 和 `summary.json` 的 `runtime_identity` 来自成功的 iphone-use MCP 调用和本次 Codex 的插件进程，详见[结果格式](docs/result-format.md#单组真机回放)。缺少证据时显示 unknown，执行器不会据此重试。正式双评分对照会标注版本未核实的记录。`agent_report` 保留 Agent 自报信息供核对。配置快照仅反映采样时的偏好，不能证明实际运行了当前源码或某个模式。

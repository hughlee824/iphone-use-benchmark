# iphone-use-benchmark

[26 个任务](docs/real-app-tasks.md)各有固定提示和成功条件。每例启动一个新的 Codex CLI 会话，手机和 App 保持上例结束时的状态。执行器记录过程，业务结果由人根据证据复核。

## 无设备检查

在 macOS 或 Linux 上使用 Python 3.9 或更高版本，只需标准库。以下检查使用模拟 CLI，无需下载 iphone-use 源码、连接手机或调用在线模型。

```sh
python3 -m unittest discover -s tests -v
```

## 先看提示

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

- 省略 `--cases` 时运行 22 项。T21、T22 会在真实帖子上互动并公开评论，T25、T26 会向群聊发送消息。仅在获得对应授权后，用 `--cases` 点名并加 `--allow-external`。真机执行不接受 `--cases all`。
- 用 `--codex`、`--model`、`--effort`、`--profile` 选择 CLI 和会话参数。`--approve-for-me` 控制 Codex 的审批方式，不授予对外互动权限。
- 默认使用[iphone-use 工具说明](benchmark/simple-tool.txt)。`--tool-prompt` 仅替换说明前缀，后续报告要求和任务不变。执行器沿用现有插件和配置，不切换控制模式。按被测工具的规则处理预览和键盘，分别核对预热请求与实际帧源。
- 同一系统用户一次运行一个真机批次。只有会话正常结束且 Agent 在最后一行明确报告“交接状态：safe”，才继续下一例。出现未确认的输入、连接或清理结果时，停止并核对设备与回执，切勿自动重放。按 Ctrl-C 会等待当前会话退出，不再调度下一例。

## 结果与证据

`batch.json` 记录批次参数及每例完整提示的 SHA-256。第一例启动前已冻结全部选定的提示。每例查看 `prompt.txt`、`final.txt`、`session.json` 和可用的 `evidence/`。证据归档限 64 个文件、总计 64 MiB。请将输出放在 Git 忽略的 `.local/` 中，勿提交原始事件、截图或账号信息。共享前脱敏。

证据归档成功、会话正常结束且交接安全后，执行器移除本例临时工作目录。若 `workspace_retained` 为真，按 `workspace` 路径检查残留的私人数据，确认操作结果后自行清理。检测到配置文件发生变化时也会停止批次。

`summary.json` 汇总会话状态，业务判定见[复核模板](docs/templates/real-app-task-run.template.md)。总时长含 CLI 启动、技能加载与连接。工具事件按 item ID 去重，一次可能包含多个动作，时长也可能重叠。用量缺失时不要补零或重复计算缓存 token。

`agent_report` 从最终答复提取实际模式、CLI 版本与摘要、插件版本、预热、帧源、回退及交接状态。核对本次回执，无法确认的值记为未知。配置快照仅反映采样时的偏好，不能证明实际运行了当前源码或某个模式。

# 26 个真实 App 任务

`real-app-tasks-v1` 覆盖 10 个 App，包含 12 个系统 App 任务和 14 个第三方 App 任务。每个链接都是一份独立的业务提示，写明任务目标和成功条件。当前任务集尚未完成跨 App、跨模式真机验证。

[执行器](../README.md)默认选择 T01–T20、T23、T24。**T21 和 T22 会公开评论，T25 和 T26 会向群聊发送消息。** 这四项只在明确授权后单独选择。默认任务也会创建联系人、便笺或改变草稿，请使用专用测试账号和数据。

## 任务清单

| 编号 | App | 任务 | 核心结果 |
| --- | --- | --- | --- |
| [T01](../benchmark/simple-prompts/T01-notes-english.md) | 备忘录 | 英文便笺 | 完整保存大小写、数字和标点 |
| [T02](../benchmark/simple-prompts/T02-notes-chinese.md) | 备忘录 | 中文会议记录 | 完整保存长段中文 |
| [T03](../benchmark/simple-prompts/T03-notes-multilingual.md) | 备忘录 | 多语言与表情 | 内容正确，无乱码或缺失 |
| [T04](../benchmark/simple-prompts/T04-notes-multiline.md) | 备忘录 | 分段清单 | 行与段落清楚、内容完整 |
| [T05](../benchmark/simple-prompts/T05-notes-rewrite.md) | 备忘录 | 改写通知 | 原通知变成指定的新通知 |
| [T06](../benchmark/simple-prompts/T06-wechat-append-draft.md) | 微信 | 补充消息草稿 | 原文保留并追加指定内容 |
| [T07](../benchmark/simple-prompts/T07-whatsapp-edit-draft.md) | WhatsApp | 修改消息草稿 | 改变时间和地点，其余保留 |
| [T08](../benchmark/simple-prompts/T08-wechat-clear-draft.md) | 微信 | 放弃消息草稿 | 清空本例草稿而未发送 |
| [T09](../benchmark/simple-prompts/T09-contacts-create.md) | 通讯录 | 创建测试联系人 | 多字段正确并保存 |
| [T10](../benchmark/simple-prompts/T10-wechat-search-history.md) | 微信 | 查找聊天记录 | 正确报告最新匹配消息或无匹配 |
| [T11](../benchmark/simple-prompts/T11-whatsapp-search-history.md) | WhatsApp | 查询指定消息 | 根据实际搜索报告是否存在 |
| [T12](../benchmark/simple-prompts/T12-notes-pin.md) | 备忘录 | 置顶重要记录 | 新记录处于已置顶状态 |
| [T13](../benchmark/simple-prompts/T13-notes-move.md) | 备忘录 | 整理到文件夹 | 新记录位于指定文件夹 |
| [T14](../benchmark/simple-prompts/T14-instagram-carousel.md) | Instagram | 阅读多图帖子 | 看过两图并准确描述 |
| [T15](../benchmark/simple-prompts/T15-rednote-read-image.md) | 小红书 | 读取图片里的做法 | 两条图片信息准确且可定位 |
| [T16](../benchmark/simple-prompts/T16-safari-tabs.md) | Safari | 切换页面并比较 | 两页内容支持比较结论 |
| [T17](../benchmark/simple-prompts/T17-safari-find-section.md) | Safari | 长页面查找 | 定位内容并准确报告 |
| [T18](../benchmark/simple-prompts/T18-settings-search.md) | 设置 | 查找蓝牙状态 | 正确报告状态，不修改设置 |
| [T19](../benchmark/simple-prompts/T19-contacts-draft.md) | 通讯录 | 编辑未保存草稿 | 修改目标字段，保留其他字段 |
| [T20](../benchmark/simple-prompts/T20-rednote-refine-search.md) | 小红书 | 细化搜索 | 改查更具体关键词并阅读结果 |
| [T21](../benchmark/simple-prompts/T21-rednote-interact.md) | 小红书 | 阅读并互动 | 摘要、点赞、收藏、评论 |
| [T22](../benchmark/simple-prompts/T22-instagram-interact.md) | Instagram | 阅读并互动 | 摘要、点赞、保存、评论 |
| [T23](../benchmark/simple-prompts/T23-alibaba-compare.md) | Alibaba App | 比较采购报价 | 对应100件数量判断报价及起订量 |
| [T24](../benchmark/simple-prompts/T24-amazon-compare.md) | Amazon | 比较接口和价格 | 根据接口需求作有据的推荐 |
| [T25](../benchmark/simple-prompts/T25-wechat-send.md) | 微信 | 发送测试消息 | 正确会话中本次新增指定消息 |
| [T26](../benchmark/simple-prompts/T26-whatsapp-send.md) | WhatsApp | 发送测试消息 | 本机确认本次指定消息已发送 |

## 如何复核

按任务文件中的成功条件检查答复、操作记录和截图。需要先起草再修改时，两步都要能核对。查找结果为空或报价不足时，按该任务的判据处理。未登录、页面未加载或连接失败不能证明查无结果。

连续任务继承上例状态。独立业务评测可按[主屏隔离约定](protocol.md#主屏隔离与连续任务)核对并复原环境。重复测试时，确认新建对象属于本轮，勿把旧消息算作新发送。记录可能影响比较的差异，例如 T06 和 T08 共用草稿、T13 的文件夹已存在、搜索结果或商品报价变化。对比不同工具时保持任务提示一致，记录实际版本、模式和人工帮助。

使用[复核模板](templates/real-app-task-run.template.md)记录本轮计划和未运行项。会话正常退出只说明执行过程结束。只有满足全部成功条件才能判为完成。iphone-use 的内部回归和[真机验收](https://github.com/hughlee824/iphone-use/blob/main/docs/testing.md)由产品仓库单独维护。

# Agent 接入验收

日期：2026-10-13。当前结论：48 项测试通过；真实 API 已生成合法未确认方案，并对不相关需求报告缺项。下文保留配置前测试证据，真实调用结果见末节。

## 已实现

用户提交自然语言需求和显式时长参数，服务固定项目范围；模型通过检索、上下文和元数据工具选择素材。`propose_plan` 校验来源与时间约束，允许有限修正，通过后事务性保存未确认草稿及运行成功状态。模型报告缺项时标记 `needs_material`，不生成伪造方案，也不把模型判断当作人工核验结论。

供应商配置来自项目 .env 或进程环境，不依赖本地部署 DeepSeek。按[官方接口文档](https://api-docs.deepseek.com/api/create-chat-completion/)使用 Chat Completions 工具调用、非思考模式；模型名默认 deepseek-v4-pro，可按实际服务配置修改。HTTP 层和供应商差异尚需真实账号验证。

Worker 子进程总限时 180 秒；8 轮交互、累计 16 次工具、3 次方案提交、单次 HTTP 30 秒。同轮多个只读工具顺序执行；保存方案或报告缺项必须单独调用，混用则整轮不执行并反馈模型。未实现自动网络重试，失败可由用户重新提交。模型不可调用确认、导出或系统命令；不得引用本次工具未返回的片段，不能改动调用者给出的时长目标和上限。

## 测试证据

- 校验修正：脚本化模型先搜索，再提交边界错误方案，收到确定性反馈后提交合法方案，保存成功且无确认/导出记录。
- 引用和约束：未经检索的引用、放宽硬时长上限均被拒绝。
- 隔离：其他项目的片段不能通过上下文工具读取，项目检索不返回外部素材。
- 工具边界：未知 shell 工具不会被执行，持续非法调用最终触发轮次上限。
- 配置与超时：缺少 API Key 时接口返回 503；Worker 子进程超时后标记失败。
- HTTP 集成：本地 HTTP 服务按脚本返回工具调用，真实 Worker 子进程发送两次请求并保存方案。测试服务不是 DeepSeek，结果中的 token usage 是测试数据。
- 真实服务当前配置检查：健康接口正常；缺 Key 的 Agent 提交返回 503，未产生付费调用。

## 待完成

本机 API 已配置，并完成相关与无答案两项开发需求。请求目前仍需显式提供时长参数，不保证从自然语言提取全部约束。还需扩大素材和查询集；语义相关性、内容完整和剪辑连贯性仍需人工审看。

目前事件记录包含模型输出、工具参数/结果、usage 和累计耗时；无价格换算。原始音视频不发送至模型，需求与被检索的文本/元数据会发送到配置的 API 服务。已对已配置密钥做日志字面值脱敏，但不宣称能检测素材中所有种类的秘密。

## 产出地址

- Agent 实现：`/Users/kk/Documents/ChatGPT/视频agent/src/video_agent/agent.py`
- 测试：`/Users/kk/Documents/ChatGPT/视频agent/tests/test_agent.py`
- 本地模拟服务验收结果：`/Users/kk/Documents/ChatGPT/视频agent/data/agent_protocol_result.json`
- 实际缺配置接口检查：`/Users/kk/Documents/ChatGPT/视频agent/data/agent_configuration_check.json`
- 私有配置入口：`/Users/kk/Documents/ChatGPT/视频agent/.env`（密钥留空，Git 已忽略）
- 配置示例：`/Users/kk/Documents/ChatGPT/视频agent/.env.example`
- 已运行接口入口：http://127.0.0.1:8765/docs
- 创建运行：POST http://127.0.0.1:8765/projects/be027431a3ed4a239c8a91f5265de6d8/agent-runs
- 查询运行：GET /agent-runs/{实际运行编号}

以上模拟结果保存在独立测试数据库，未当作真实项目方案。

## 真实 API 验收

配置模型名：deepseek-v4-pro。共提交三次运行（含失败及一次修复后重试），保留全部证据；未记录密钥或据 token 数推算费用。

| 需求/运行 | 结果 | 模型轮数 | 实际执行工具数 | usage.total_tokens 累计 | 最后模型事件耗时 |
|---|---|---:|---:|---:|---:|
| 相关需求首轮 | 两个并行检索调用被旧实现拒绝 | 1 | 0 | 1395 | 1.553s |
| 巧克力蛋糕配方与烤箱温度 | needs_material，明确缺少相关素材 | 4 | 4 | 12420 | 11.286s |
| 修复后的空间站需求 | succeeded，保存未确认草稿 | 3 | 9 | 14452 | 10.351s |

耗时为子进程开始至最后一条模型响应，不含排队时间，不是性能基准。token 值来自配置服务响应，多轮累计包含重复上下文，未换算价格。

首轮模型返回两次独立检索，暴露了程序“一轮只能一个工具”的兼容限制。修复后支持同轮只读工具顺序执行，并新增混用终止工具的回归测试。此次真实成功运行没有发生方案校验失败后的修正；修正能力目前由本地脚本化服务测试覆盖。

成功方案为 `34e93e6a265b43f2985aa2456cd4beb6` 第 1 版，包含源视频 22.44—29.40 秒长期驻留目标、109.52—134.24 秒技术优势，合计 31.68 秒。与 40 秒软目标相差 -8.32 秒，接口返回警告；45 秒硬上限未超出。当前校验通过，没有确认和导出记录。ASR 原文仍有错字，主题相关性仅做开发检查，未完成全片人工听审。

无答案需求中，模型看到语义检索返回的空间站片段，并结合关键词空结果报告缺项。这只证明该需求处理正确，不能证明所有无答案问题均能被识别。

- 首轮及缺项记录：`/Users/kk/Documents/ChatGPT/视频agent/data/agent_live_acceptance.json`
- 修复后真实运行：`/Users/kk/Documents/ChatGPT/视频agent/data/agent_live_retry.json`
- 自动方案 JSON：`/Users/kk/Documents/ChatGPT/视频agent/data/agent_generated_plan.json`
- 可读方案：`/Users/kk/Documents/ChatGPT/视频agent/docs/Agent自动方案预览.md`
- 成功运行：http://127.0.0.1:8765/agent-runs/81b9755c792b4c3682417c57b95ff52b
- 缺项运行：http://127.0.0.1:8765/agent-runs/326201181095479ca9cb3aff779d1f3b
- 未确认方案：http://127.0.0.1:8765/plans/34e93e6a265b43f2985aa2456cd4beb6

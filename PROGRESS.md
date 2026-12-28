# 项目进度

## 当前状态（2026-12-29）

模板已完成并公开在 GitHub（`main`），首版可用：

- 定位：安全优先的 LangGraph Agent 编排模板，模型决策 + 8 道确定性闸门，零外部服务即可跑通全链路。
- 代码：`safe_orchestrator/` 包（图装配、契约、置信度融合、权限/风险/核验/HITL/执行/回复节点、存储、写断言守卫、CLI、示例笔记域与离线规则规划器），MIT 许可。
- 文档：`README.md`（架构图、8 道防线表、演示实录、接入真实模型、自定义工具、配置表、边界、Roadmap）。
- CI：GitHub Actions 在 Python 3.11 / 3.12 上安装包、跑测试、跑 CLI 演示。

## 验证基线

| 项 | 结果 |
|----|------|
| 离线单测 `python -m unittest discover -s tests -v` | 71/71 通过（约 2s，纯离线） |
| CLI 演示 `python -m safe_orchestrator.cli --demo --role boss` | 通过，输出与 README「演示实录」一致 |
| 权限演示 `--role staff` 删除请求 | 被 auth 节点拒绝，数据未变 |
| CI（GitHub Actions，3.11 / 3.12） | 最近一次 push 为绿 |

## 2026-12-28 审查与修复

通读 README 与全部模块，对照运行行为复核文档数字与命令。修掉三个问题：

1. 否定式确认被当成同意执行。挂起确认卡后回复「不确定」「不确认」「先不确认」「我没确认」「not confirm」「don't confirm」，`_matches_choice` 的子串匹配会把其中的「确定 / 确认 / confirm」当成肯定答复，直接执行写操作（实测删掉了笔记）。修复：`graph.py` 新增 `_negated_before`，命中词紧邻否定前缀时跳过；全部命中都被否定则退回「取消挂起 + 当作新指令」。测试：`ConfirmationConsentTest.test_negated_confirmation_does_not_execute`，覆盖 6 种措辞。
2. 挂起确认恢复前未按当前主体复核权限。A 提出删除进入确认卡后，同一 `thread_id` 上换一个没有 `notes:delete` 权限的主体回「确认」，仍会按旧主体权限执行。修复：`Orchestrator.chat` 恢复前调 `_deny_resume_if_out_of_scope`，不满足则取消挂起、写 `permission_denied` 审计并返回拒绝话术。测试：`test_resume_confirm_rechecks_scope`、`test_confirmation_after_denied_resume_is_still_cancelled`。
3. 包文档字符串示例属性写错。`safe_orchestrator/__init__.py` 里的 `print(result.reply)` 改为 `print(result.texts[0], result.status)`。

复核无问题：README 的测试数量、演示输出、配置默认值、决策矩阵、契约字段与实现一致；黑名单递归拒绝、缺槽服务端重算、核验 fail-open / shadow / enforce 行为与文档一致；仓库内没有公司/业务名称、密钥、本机路径等敏感信息。

## 已知边界（按模板取舍保留，不是缺陷）

- 写断言守卫是启发式词表，只在用户输入像写指令或模型声明 claims 时扫描。
- 离线规则规划器只覆盖示例笔记域的简单语法，多轮续接只做单必填槽直填。
- 内置存储与 checkpointer 均为内存实现，生产按 README「接入生产：可替换组件」同接口替换。

## 2026-12-29 文档与注释改写

去掉仓库里的 AI 腔：

- 包内 22 个文件的模块 docstring 与注释压缩，去掉编号小节、横幅分隔线、加粗口号和注释里的 emoji；
- README 去掉英文 TL;DR、多余徽章和营销句，架构图节点文案收短；
- PROGRESS.md 改成这份朴素记法。

保留了关键 why：核验 fail-open、离线规划器刻意漏判求方法句、黑名单递归拒绝、否定式确认不算同意。运行时回复文案与提示词没动。

行为零改动：改写前后对每个 .py 做 AST 比对（去掉 docstring 后完全一致），71 项单测通过，CLI 演示输出与 README 实录一致。

## 下一步

- 按 Roadmap 推进：`plan` 多步动作拆解与逐步核验/HITL、槽位抽取器解耦、SQLite/PostgreSQL 参考实现、流式与 FastAPI/SSE 适配层。
- 接真实模型（OpenAI 兼容端点）做一轮端到端人工验收，并记录核验提示词的调优结果。
- 保持 CI 绿；改动测试数量或演示输出时同步 README。

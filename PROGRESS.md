# 项目进度（2026-12-28）

## 当前状态

模板已完成并公开在 GitHub（`main`），首版可用：

- **定位**：安全优先的 LangGraph Agent 编排模板——LLM-First 决策 + 8 道确定性闸门，零外部服务即可跑通全链路。
- **代码**：`safe_orchestrator/` 包（图装配、契约、置信度融合、权限/风险/核验/HITL/执行/回复节点、存储、写断言守卫、CLI、示例笔记域与离线规则规划器），MIT 许可。
- **文档**：`README.md`（架构图、8 道防线表、演示实录、接入真实模型、自定义工具、配置表、取舍与边界、Roadmap）。
- **CI**：GitHub Actions 在 Python 3.11 / 3.12 上安装包、跑测试、跑 CLI 演示，当前为绿。

## 验证基线

| 项 | 结果 |
|----|------|
| 离线单测 `python -m unittest discover -s tests -v` | 71/71 通过（约 2s，纯离线） |
| CLI 演示 `python -m safe_orchestrator.cli --demo --role boss` | 通过，输出与 README「演示实录」一致 |
| 权限演示 `--role staff` 删除请求 | 被 auth 节点拒绝，数据未变 |
| CI（GitHub Actions，3.11 / 3.12） | 最近一次 push 为绿 |

## 本轮客观审查（2026-12-28）

按「不偏袒、不强行挑刺」口径通读了 README 与全部模块，对照运行行为复核文档数字与命令，结论如下。

### 已发现并修复的问题

1. **否定式确认会被当成同意执行（安全缺陷，已修）**
   - 现象：挂起确认卡后回复「不确定」「不确认」「先不确认」「我没确认」「not confirm」，`_matches_choice`
     的子串匹配会把其中的「确定 / 确认 / confirm」当成肯定答复，直接执行写操作（实测删除了笔记）。
   - 修复：`graph.py` 新增 `_negated_before`，命中词紧邻否定前缀（中文否定字/词、英文 not/no/never/don't…）
     时跳过该命中；全部命中都被否定则不算确认，退回「取消待确认 + 当作新指令」的 fail-safe 路径。
   - 测试：`tests/test_flows.py` 新增 `ConfirmationConsentTest.test_negated_confirmation_does_not_execute`（6 种措辞）。
2. **挂起确认恢复前未按当前主体复核权限（安全缺陷，已修）**
   - 现象：A 提出删除进入确认卡后，同一 `thread_id` 上换一个无 `notes:delete` 权限的主体回「确认」，
     仍会按旧主体权限执行。
   - 修复：`Orchestrator.chat` 恢复确认前调 `_deny_resume_if_out_of_scope`，按当前 `principal.scopes`
     复核待执行工具的 `scope`；不满足则取消挂起、写 `permission_denied` 审计并返回拒绝话术。
   - 测试：新增 `test_resume_confirm_rechecks_scope`、`test_confirmation_after_denied_resume_is_still_cancelled`。
3. **包文档字符串示例属性写错（文档缺陷，已修）**
   - 现象：`safe_orchestrator/__init__.py` 快速开始示例 `print(result.reply)`，`TurnResult` 实际字段是 `texts / status`。
   - 修复：改为 `print(result.texts[0], result.status)`。

### 复核确认无问题的项

- README 中的测试数量、演示输出、配置默认值、决策矩阵（写操作仅 high 放行）、契约字段与实现一致。
- 黑名单字段递归拒绝、缺槽服务端重算、核验 fail-open / shadow / enforce 行为与文档一致。
- 脱敏扫描：仓库内无公司/业务/密钥/本机路径等敏感信息；`.gitignore` 覆盖运行态产物，`git ls-files` 无多余文件。
- 包安装、CLI 入口与 `tests._support` 导入在干净环境下可用。

### 已知边界（非缺陷，按模板取舍保留）

- 写断言守卫是启发式词表，刻意只在「像写指令」的武装轮或模型声明 claims 时扫描，以减少误拦。
- 离线规则规划器只覆盖示例笔记域的简单语法，多轮续接只做单必填槽直填（用于演示，不代表真实模型能力）。
- 内置存储与 checkpointer 均为内存实现，生产按 README「接入生产：可替换组件」同接口替换。

## 下一步

- 按 Roadmap 推进：`plan` 多步动作拆解与逐步核验/HITL、槽位抽取器解耦、SQLite/PostgreSQL 参考实现、流式与 FastAPI/SSE 适配层。
- 接真实模型（OpenAI 兼容端点）做一轮端到端人工验收并补充真实模型下的核验提示词调优记录。
- 保持 CI 绿；每次改动同步 README 的数字与测试覆盖说明。

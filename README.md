# langgraph-safe-orchestrator

[![tests](https://github.com/sunamamx/langgraph-safe-orchestrator/actions/workflows/ci.yml/badge.svg)](https://github.com/sunamamx/langgraph-safe-orchestrator/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.11%2B-blue)
![license](https://img.shields.io/badge/license-MIT-green)

> **English TL;DR** — A safety-first LangGraph orchestration template for LLM tool-calling agents.
> "Recognition may be wrong; the gates must not be." It pairs LLM-First decision making with
> deterministic gates: Decision contract validation, multi-signal confidence gating, RBAC,
> pre-execution intent-action verification, HITL interrupt/resume approval, idempotency,
> undo snapshots, append-only audit, deterministic receipts and a fake-write-claim guard.
> Zero external services required — clone and run `python -m safe_orchestrator.cli --demo --role boss`.

安全优先的 **LangGraph** Agent 编排模板：把「LLM 自由决策」关进确定性闸门里。

## 一句话设计原则

> **识别可以错，闸门不能错；闸门只认工具事实，不认模型说法。**

LLM-First 让 Agent 足够灵活，但真实生产里最危险的失败不是「不做」，而是「做错」：

- 把求方法句当指令执行（用户问「怎么删除 n1」，结果真的删了）；
- 模型编造参数、跳确认、甚至输出 `skip_hitl: true`；
- 模型声称「参数齐了」其实缺必填槽；
- 工具根本没执行，模型却回复「已为您修改成功」。

本模板把在真实生产系统里验证过的 **8 道防线**抽成可复用的骨架，只依赖 `langgraph >= 1.3`，
自带内存示例域与离线规则规划器，克隆即可跑通全链路演示与 71 项离线测试。

## 架构

```mermaid
flowchart TD
    U([用户输入]) --> D["decide 节点<br/>LLM-First Decision JSON<br/>契约校验 + 1 次纠错 + 服务端缺槽重算 + 置信度融合"]
    D -->|"action=reply / none<br/>或置信度 low"| R["reply<br/>确定性兜底 + 写断言守卫"]
    D -->|"缺必填槽 / 写操作置信度 medium"| CL["clarify<br/>追问并保留 pending 跨轮续接"]
    D -->|"action=tool 且置信度达标"| A["auth 权限闸门<br/>scope 不在 scopes → 拒绝"]
    A -->|越权| R
    A -->|放行| RK["risk 按工具声明分级<br/>hitl / snapshot / audit"]
    RK --> V["verify 执行前核验<br/>原话 vs 待执行动作<br/>fail-open · shadow / enforce"]
    V -->|不一致| CL
    V -->|通过| H{"hitl 需要确认?"}
    H -->|"是：interrupt 确认卡"| HC["等待用户确认<br/>确认 → resume / 取消 → reply"]
    HC -->|"确认"| E["execute<br/>幂等键 · 撤销快照 · 只增审计"]
    HC -->|"取消"| R
    H -->|否| E
    E --> R
    CL --> END1([END])
    R --> END2([END])
```

### 八道防线

| # | 防线 | 所在位置 | 拦截的失败模式 | 失败时行为 |
|---|------|----------|----------------|------------|
| 1 | **Decision 契约校验 + 纠错** | `contract/decision.py` · `nodes/decide.py` | 非法 JSON、未知字段/参数、超枚举、`skip_hitl` 等越权字段（递归扫描整条拒绝） | 带错误清单让模型纠错 1 次；仍不合法 → 诚实回复，不执行 |
| 2 | **服务端缺槽重算** | `nodes/decide.py` | 模型说「参数齐了」其实缺必填槽 | 强制转追问，保留 `pending_slots` 供下一轮续接 |
| 3 | **多维置信度门控** | `contract/confidence.py` | 模型口头自信但语义含糊 / 求方法句 / 写操作把握不足 | 只读 high/medium 放行；**写操作只放行 high**；写 medium → 确认式追问；low → 诚实回复 |
| 4 | **权限闸门（RBAC）** | `nodes/auth.py` | 越权调用（例如员工执行删除） | 确定性拒绝 + 审计，先于任何执行 |
| 5 | **执行前核验** | `nodes/verify.py` · `guards/verify.py` | 求方法句当指令、动作/对象/数值被曲解、参数缺失 | `enforce`：转追问并保留 pending，不执行；`shadow`：只记日志；超时/异常/不可解析 → **放行**（fail-open，安全兜底另有权限/HITL/幂等） |
| 6 | **HITL 确认卡** | `nodes/hitl.py` | 高风险写操作未经人工确认 | `interrupt` 挂起，同一 `thread_id` 用 `Command(resume=...)` 恢复；未知恢复值与否定式（「不确定 / 不确认 / not confirm」）按「取消」处理；恢复确认前按当前主体复核权限 |
| 7 | **幂等 + 撤销快照 + 只增审计** | `nodes/execute.py` · `stores.py` | 重放/双击确认导致二次写入；审计可篡改 | 幂等键命中直接回放；写前快照存 `undo_token` 支持 `/undo`；审计只增、返回深拷贝 |
| 8 | **确定性回执 + 写断言守卫** | `nodes/reply.py` · `write_guard.py` | 模型编造假成功回执 / 空头承诺 | 写回执不经 LLM 生成；LLM 文本里出现「已为您删除 / 我来帮你改」且无真实写结果 → 替换为诚实话术 |

## 快速开始

要求 Python ≥ 3.11，核心依赖只有 `langgraph >= 1.3`（其余均为标准库）：

```bash
pip install -e .

# 离线一键演示（无需 API Key，内置示例笔记域 + 规则规划器）
python -m safe_orchestrator.cli --demo --role boss

# 交互式对话（/undo 撤销写操作，/audit 查看审计，/quit 退出）
python -m safe_orchestrator.cli --role boss

# 员工角色：没有 notes:delete 权限，删除会被权限闸门拒绝
python -m safe_orchestrator.cli --role staff

# 跑测试（标准库 unittest，全离线，约 1 秒）
python -m unittest discover -s tests -v
```

### 演示实录（节选）

```text
用户> 新建笔记 买菜 牛奶、鸡蛋
助手> ✅ 已创建笔记 n3「买菜」。
       输入 /undo 可撤销本次操作。

用户> 怎么删除笔记 n1
助手> 执行前核验未通过：用户是在询问方法，并没有明确要求执行这个操作。 如果你确实要「删除一条笔记」，
       请直接回复确认或补充说明；如果只是询问方法，可以忽略这条。

用户> 确认
助手> 🔒 请确认：删除一条笔记
       参数：笔记编号（如 n1）=n1
       确认后将实际执行该写操作，执行后可在本次会话中用 /undo 撤销。
       回复「确认」执行，或「取消」放弃。

用户> 确认
助手> ✅ 已删除笔记 n1「购物清单」。
       输入 /undo 可撤销本次操作。

用户> /undo
助手> ↩️ 已恢复笔记 n1「购物清单」。

用户> 新建笔记
助手> 执行「新建笔记」还缺少：「笔记标题」。请补充后再试。

用户> 读书计划
助手> ✅ 已创建笔记 n4「读书计划」。
```

> 离线规划器在「怎么删除笔记 n1」上**刻意模拟**一个会漏判求方法句的模型（把它选成删除工具），
> 用来展示执行前核验如何在确认卡之前拦住误操作；真实大模型上这道防线同样生效。

## 接入真实大模型

任何 OpenAI Chat Completions 兼容端点（OpenAI / DeepSeek / 通义 / vLLM / Ollama …）都可以：

```bash
pip install -e ".[openai]"
set ORCH_LLM_MODEL=deepseek-chat            # PowerShell: $env:ORCH_LLM_MODEL="deepseek-chat"
set ORCH_LLM_API_KEY=sk-...
set ORCH_LLM_BASE_URL=https://api.deepseek.com/v1
python -m safe_orchestrator.cli --llm openai --role boss
```

代码里使用：

```python
from safe_orchestrator import Orchestrator
from safe_orchestrator.demo.notes import build_demo_registry
from safe_orchestrator.llm import llm_from_env

registry, store = build_demo_registry()
orch = Orchestrator(registry=registry, llm=llm_from_env())

principal = {"user_id": "u1", "role": "boss", "scopes": ["notes:read", "notes:write", "notes:delete"]}
result = await orch.chat(principal=principal, thread_id="session-1", text="删除笔记 n1")
if result.pending_confirmation:                 # 停在确认卡上
    result = await orch.chat(principal=principal, thread_id="session-1", text="确认")
print(result.texts[0], result.status)

undo = await orch.undo(principal=principal, thread_id="session-1")
```

也可以实现自己的 `LLM` 协议（`async def complete(self, *, system, user, purpose) -> str`），
`purpose` 为 `"decide"`（输出 Decision JSON）或 `"verify"`（输出核验 JSON）。

## 定义你自己的工具

工具的风险元数据全部来自声明（**单一事实源**），模型说什么不算数：

```python
from safe_orchestrator import Orchestrator, Slot, ToolRegistry, ToolResult, tool_group
from safe_orchestrator.demo.offline_llm import RuleBasedLLM

def undo_create_ticket(token: dict) -> ToolResult:
    db.delete(token["id"])
    return ToolResult(ok=True, message="已撤销建单。")

@tool_group(
    name="create_ticket",
    description="新建工单",
    slots=(
        Slot("title", "工单标题", required=True),
        Slot("priority", "优先级", required=False, enum=("low", "high")),
    ),
    write=True,
    scope="ticket:write",
    snapshot=True,          # 写成功后保存撤销快照
    undo=undo_create_ticket,
)
def create_ticket(title: str, priority: str = "low") -> ToolResult:
    ticket = db.insert(title=title, priority=priority)
    return ToolResult(ok=True, message=f"已创建工单 #{ticket['id']}。", undo_token={"id": ticket["id"]})

registry = ToolRegistry([create_ticket])
orch = Orchestrator(registry=registry, llm=RuleBasedLLM())
```

`Tool` 字段：

| 字段 | 含义 |
|------|------|
| `slots` | 参数声明：`required` / `type`（string、integer、number、boolean）/ `enum`；Decision 的参数按此校验与归一化 |
| `read` / `write=True` | 只读还是写操作；写操作置信度阈值更高，且写结果走确定性回执 |
| `scope` | 执行所需权限；主体 `scopes` 不含且无 `"*"` 时被 `auth` 节点拒绝 |
| `hitl=True` | 写操作执行前必须通过确认卡（`interrupt` / `resume`） |
| `snapshot=True` + `undo_fn` | 写成功后保存 `undo_token`，支持 `orch.undo()` 撤销 |
| `func` | 只接受槽位关键字参数，返回 `ToolResult`（`ok / message / data / error / undo_token`） |

## Decision 契约

模型每次只输出一个 JSON 对象（`DECISION_SCHEMA` 是其声明式副本，真正执行的是纯 Python 的
`validate_decision()`）：

```json
{
  "version": 1,
  "action": "tool | ask | reply | none",
  "confidence": 0.92,
  "ambiguity": "none | howto_question | identity_or_chat | missing_target | multi_candidate | unclear_intent",
  "tool": {"group": "delete_note", "args": {"id": "n1"}},
  "ask": {"missing": [{"name": "id", "reason": "没说编号"}], "question": "请问要删除哪一条笔记？"},
  "reply": "action=reply 时的直接回答",
  "claims": [{"type": "write_done | delete_done | value_submitted"}],
  "reason": "不超过 40 字的判断依据"
}
```

校验分层：未知顶层字段拒绝 → 安全字段黑名单递归拒绝 → 枚举 → 工具白名单 → 参数槽位白名单与类型/枚举归一 →
`ask.missing` 只能问服务端重算出的真缺槽。

## 配置项（`OrchestratorConfig`）

| 字段 | 默认值 | 说明 |
|------|--------|------|
| `confidence` | 读 0.75/0.45，写 0.85/0.55，`cls_weight=0.30` … | 多维置信度阈值与融合权重 |
| `max_corrections` | `1` | Decision 校验失败后允许带错误清单纠错的轮数 |
| `verify_mode` | `"enforce"` | 执行前核验：`off` / `shadow`（只记录）/ `enforce`（不通过转追问） |
| `verify_writes_only` | `True` | 是否只对写操作做核验 |
| `verify_timeout_s` | `8.0` | 核验超时（超时 = 放行） |
| `decide_timeout_s` | `30.0` | 决策超时（超时 = 降级诚实回复） |
| `confirm_words` / `cancel_words` | 中英文确认/取消词表 | 确认卡应答识别 |
| `undo_hint` | `"输入 /undo 可撤销本次操作。"` | 可撤销写操作回执末尾提示 |

可选的外部意图分类器信号：调用 `orch.chat(..., signals={"cls_label": "list_notes", "cls_conf": 0.93, "cls_margin": 0.4})`
传入即可参与置信度融合；不传时权重自动归零、不惩罚。

## 接入生产：可替换组件

| 组件 | 默认实现 | 生产替换建议 |
|------|----------|--------------|
| Checkpointer | `InMemorySaver` | `AsyncSqliteSaver` / `PostgresSaver`（构造 `Orchestrator(checkpointer=...)` 传入） |
| 审计 / 幂等 / 快照 | `AuditStore` / `IdempotencyStore` / `SnapshotStore`（线程安全内存） | 同接口替换为 PostgreSQL（只增审计 + 快照）与 Redis（幂等键） |
| 决策 / 核验模型 | `RuleBasedLLM`（离线）或 `OpenAICompatibleLLM` | 任意 OpenAI 兼容端点；可给 decide 与 verify 配不同模型 |
| 业务工具 | `demo/notes.py` 内存笔记 | 你自己的工具函数 + `Tool` 声明 |

## 项目结构

```text
safe_orchestrator/
├── graph.py              # 图装配 build_graph + 门面 Orchestrator / TurnResult
├── state.py              # GraphState（所有状态通道必须在此声明）
├── config.py             # OrchestratorConfig
├── runtime.py            # 节点共享运行时（注册表 / LLM / 配置 / 三类存储）
├── registry.py           # Slot / Tool / ToolResult / ToolRegistry / @tool_group / 参数归一
├── stores.py             # AuditStore（只增）/ IdempotencyStore / SnapshotStore
├── write_guard.py        # 假写回执 / 空头承诺检测
├── llm.py                # LLM 协议 + OpenAI 兼容实现
├── cli.py                # 交互式与演示 CLI
├── contract/
│   ├── decision.py       # Decision 契约解析与确定性校验
│   └── confidence.py     # 多维置信度融合与分级决策矩阵
├── guards/
│   └── verify.py         # 执行前核验提示词与输出解析
├── nodes/
│   ├── decide.py         # LLM 决策 + 纠错 + 缺槽重算 + 置信度门控
│   ├── auth.py           # RBAC 权限闸门
│   ├── risk.py           # 按工具声明分级 hitl / snapshot / audit
│   ├── verify.py         # 执行前核验（fail-open · shadow/enforce）
│   ├── hitl.py           # 确认卡 interrupt/resume
│   ├── execute.py        # 幂等 + 撤销快照 + 只增审计
│   ├── clarify.py        # 追问输出
│   └── reply.py          # 确定性回执 + 写断言守卫
└── demo/
    ├── notes.py          # 示例笔记域（只读 / 写 / HITL / 独立权限 / 可撤销）
    └── offline_llm.py    # 离线规则规划器
tests/                    # 71 项 unittest：契约、置信度、写守卫、端到端流程
```

## 测试覆盖

```bash
python -m unittest discover -s tests -v
# Ran 71 tests in ~2s — OK
```

- `test_decision_contract.py`：JSON 抠取、未知字段、递归黑名单、枚举/类型归一、`ask` 真缺槽校验、claims 白名单；
- `test_confidence.py`：读写阈值、歧义封顶、缺槽封顶、分类器一致/冲突/边界/未就绪、`allows_tool` 矩阵；
- `test_write_guard.py`：完成断言、空头承诺与误报对照；
- `test_flows.py`：端到端只读/写回执/撤销、HITL 确认与取消、新指令打断待确认、宽松确认措辞、否定式确认不执行、
  越权确认被拒与挂起恢复前权限复核、越权拒绝、
  缺槽追问续接、执行前核验拦截求方法句、`shadow` 模式、核验异常 fail-open、分类器信号融合、
  置信度 medium 写转确认、纠错重试、无效决策兜底、黑名单字段拒绝、三类假写回执拦截、幂等重放。

## 设计取舍与边界

- **聚焦单动作决策**：不内置一句话多动作 `plan` 编排（`action` 枚举留了扩展位，可在 `decide` 后接 fan-out 子图）；
- **确定性回复优先**：写回执与只读结构化结果直接渲染工具文本，不让 LLM 二次润色，物理上杜绝假回执；
- **核验 fail-open**：执行前核验是增量防线而非安全闸门，真正的安全由权限、HITL、幂等与审计兜底；
- **写守卫是启发式词表**：只在「像写指令」的武装轮或模型声明 claims 时扫描，刻意放宽以减少误拦；
- **内置存储是内存实现**：方便离线演示与测试；生产请按同接口替换为 PostgreSQL / Redis；
- **不包含**多租户数据隔离、向量召回、RAG、流式 UI 等产品层能力——这是一个可嵌入的编排骨架。

## Roadmap

- [ ] `plan` 多步动作拆解与逐步核验/HITL
- [ ] 槽位抽取器（把自然语言取值与 Decision 契约解耦）
- [ ] SQLite / PostgreSQL checkpointer 与审计/快照参考实现
- [ ] 流式输出与 FastAPI / SSE 适配层

## License

[MIT](LICENSE)

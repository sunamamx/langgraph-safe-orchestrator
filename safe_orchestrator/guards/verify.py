"""执行前核验（Pre-Exec Verify）：用一次很短的模型调用核对「用户原话」与「即将执行的动作」是否一致。

LLM 被放权到「能自己选工具 + 填参数」之后，最危险的失败不是「不做」，而是「做错」——
把求方法句当成真指令、把 A 的参数套到 B、把「降到 89」执行成「改成 189」。

设计约束：

1. **只做意图-动作一致性**：权限（auth）、风险分级（risk）、确认卡（hitl）各司其职，
   这里不重复实现，免得两套判定漂移；
2. **超时 / 异常 / 输出不可解析 = 放行（fail-open）**：核验是增量防线，不是安全闸门；
   权限、HITL、幂等、撤销快照一步都没少，卡死在这里比漏判更糟；
3. ``shadow`` 模式只记录不拦截（先看误报率再收紧）；``enforce`` 模式不通过转追问；
4. 不通过时**优先追问而不是放弃**：待办上下文保留，用户回一句确认即可继续。
"""
from __future__ import annotations

import re

from ..contract.decision import extract_json_object

VERIFY_SYSTEM_PROMPT = """你是执行前核验器。只判断一件事：用户这句话，是否真的要求执行下面这个动作。
只输出一个 JSON 对象，不要解释、不要 markdown 代码块：
{"consistent": true 或 false, "drift_type": "none|target_mismatch|action_mismatch|just_asking_howto|user_abandoned", "reason": "一句话中文说明"}

判 false 的情形与 drift_type：
- just_asking_howto：用户在询问方法、规则或步骤（「怎么删」「如何做」），不是要求你执行；
- user_abandoned：用户已经放弃、取消或切换话题（「算了」「不弄了」）、纯闲聊或身份问句；
- target_mismatch：动作对象与用户原话明确说的不是同一个；
- action_mismatch：动作性质或参数被曲解（用户想查询却要写、数值被改错等）。

判 true 的情形（drift_type=none）：
- 用户原话就是对这件事的明确指令；
- 上一轮已经在追问 / 确认这件事，这一轮用户补充了所缺的值或明确回复确认。
不要因为「可能有别的意思」就一律 false；理由不充分时判 true，交给后续确认卡兜底。

重要：reason 会直接展示给用户，必须使用自然中文，禁止出现任何英文工具名或英文参数名。"""

_HOWTO_RE = re.compile(r"(怎么|如何|怎样|为什么|能不能|可不可以|可以吗|教我|步骤|方法|procedure|how\s+to)", re.I)


def howto_like(text: str) -> bool:
    """窄表：这句更像在问方法而不是下指令（供核验与观测使用）。"""
    return bool(_HOWTO_RE.search(str(text or "")))


def parse_verdict(raw: str) -> dict | None:
    """解析核验模型输出；拿不到可用的 ``consistent`` 布尔值时返回 None（调用方按放行处理）。"""
    obj = extract_json_object(str(raw or ""))
    if not isinstance(obj, dict):
        return None
    consistent = obj.get("consistent")
    if not isinstance(consistent, bool):
        return None
    drift = str(obj.get("drift_type") or ("none" if consistent else "action_mismatch")).strip()
    reason = str(obj.get("reason") or "").strip()[:200]
    return {"consistent": consistent, "drift_type": drift, "reason": reason}

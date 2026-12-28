"""执行前核验的提示词与输出解析。

只判意图-动作一致性：权限、风险分级、确认卡各有各的节点，这里不重复实现，免得两套判定漂移。
拿不到可用的 consistent 布尔值时 parse_verdict 返回 None，调用方按放行处理。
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
    """解析核验模型输出；拿不到可用的 consistent 布尔值时返回 None。"""
    obj = extract_json_object(str(raw or ""))
    if not isinstance(obj, dict):
        return None
    consistent = obj.get("consistent")
    if not isinstance(consistent, bool):
        return None
    drift = str(obj.get("drift_type") or ("none" if consistent else "action_mismatch")).strip()
    reason = str(obj.get("reason") or "").strip()[:200]
    return {"consistent": consistent, "drift_type": drift, "reason": reason}

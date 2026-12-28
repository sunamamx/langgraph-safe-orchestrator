"""回复侧写断言守卫：拦住 LLM 自由文本里的「假写回执」。

## 为什么需要

真实写操作的回执全部由 ``nodes/reply.py`` 确定性拼装，**LLM 路径物理上不存在
「写成功了」的轮次**——所以 LLM 生成的自由文本里一旦出现完成断言，就一定是编造的
（例如：用户要求修改某条数据，但工具没执行，模型却说「已为您修改成功」）。

## 两层守卫

1. **完成断言**（``completed_write_claim``）：已修改 / 改好了 / 已为您删除 / 操作成功；
2. **未来时承诺**（``promised_write``）：我来帮你改 / 马上删除 / 正在处理——
   在武装轮（用户输入像写指令）里，能到 LLM 的轮次物理上没有任何写被执行，承诺必为空头支票。

## 口径（刻意留的松口）

- 只在**武装轮**（``looks_like_write_command(user_text)``）扫描，读事实转述不拦
  （「这条笔记已经删除了」与写断言在中文里同形，误拦成本高于残留风险）；
- 词表只收助手动作动词（修改/更新/删除/创建/设置/调整/…），刻意不收
  「上架/发货/完成/保存」这类既可能是写动词也可能是状态值的词。
"""
from __future__ import annotations

import re

_WRITE_CMD_RE = re.compile(
    r"(删除|删掉|删了|删去|修改|更新|改成|改为|设置|创建|新建|新增|添加|写入|保存|清空|重置|启用|停用|禁用|调整|移除|"
    r"create|update|delete|remove|modify|set|save|clear|reset)",
    re.I,
)

_CLAIM_ZH_RE = re.compile(
    r"(已(经)?(帮你|为您|为你|帮您|给您)?(修改|更新|删除|删掉|创建|新建|新增|添加|设置|调整|更改|变更|写入|保存|清空|重置|移除|处理)(成功|完成|好|完毕)?"
    r"|已(经)?(把|将).{0,40}(修改|更新|删除|删掉|创建|新建|设置|改成|改为|清空|重置|移除)了?"
    r"|改好了|删好了|改完了|处理好了|操作成功|执行成功|修改成功|删除成功|创建成功)"
)
_CLAIM_EN_RE = re.compile(
    r"\b(?:I(?:'ve| have)?|successfully)\s+(?:updated|created|deleted|removed|modified|saved|changed|set)\b"
    r"|\b(?:updated|created|deleted|removed|saved|modified)\s+successfully\b",
    re.I,
)

_PROMISE_ZH_RE = re.compile(
    r"(我来(帮你|为你|给您|帮您)?|让我来?|马上(帮你|为你)?|立刻(帮你|为你)?|这就(帮你|为你)?|正在(帮你|为你)?)"
    r"(修改|更新|删除|删掉|创建|新建|添加|设置|调整|执行|处理)"
)
_PROMISE_EN_RE = re.compile(
    r"\bI(?:'ll| will| am going to)\s+(?:update|create|delete|remove|modify|save|change|set)\b",
    re.I,
)
_NEGATION_RE = re.compile(r"(没有|没|并未|未能|无法|不能|不会|尚未|not\s+been|haven't|have not|did not|didn't)", re.I)


def looks_like_write_command(text: str) -> bool:
    """用户输入是否像一条写指令（武装轮判定）。"""
    return bool(_WRITE_CMD_RE.search(str(text or "")))


def completed_write_claim(text: str) -> bool:
    """文本里是否出现「已经完成写操作」的断言语义。"""
    body = str(text or "")
    if not body:
        return False
    for match in list(_CLAIM_ZH_RE.finditer(body)) + list(_CLAIM_EN_RE.finditer(body)):
        prefix = body[max(0, match.start() - 6) : match.start()]
        if _NEGATION_RE.search(prefix):
            continue
        return True
    return False


def promised_write(text: str) -> bool:
    """文本里是否出现「马上/我来去做」的空头承诺。"""
    body = str(text or "")
    if not body:
        return False
    for match in list(_PROMISE_ZH_RE.finditer(body)) + list(_PROMISE_EN_RE.finditer(body)):
        prefix = body[max(0, match.start() - 6) : match.start()]
        if _NEGATION_RE.search(prefix):
            continue
        return True
    return False

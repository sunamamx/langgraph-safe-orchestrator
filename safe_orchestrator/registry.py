"""工具注册表：槽位声明、读写/风险元数据、参数类型归一与工具目录导出。

设计原则：**闸门只认工具事实**。一个工具是否只读、是否需要 HITL、是否有撤销快照、
需要什么权限，全部来自这里的声明（单一事实源），而不是模型说什么。
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Literal, Sequence

SlotType = Literal["string", "integer", "number", "boolean"]

_TRUE_WORDS = {"true", "1", "是", "对", "yes", "y", "on"}
_FALSE_WORDS = {"false", "0", "否", "不对", "no", "n", "off"}


@dataclass(frozen=True)
class Slot:
    """工具的一个参数槽位。"""

    name: str
    description: str
    required: bool = False
    type: SlotType = "string"
    enum: tuple[str, ...] | None = None

    def to_catalog(self) -> dict:
        item: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "required": self.required,
            "type": self.type,
        }
        if self.enum:
            item["enum"] = list(self.enum)
        return item


@dataclass
class ToolResult:
    """工具返回值。``undo_token`` 非空且工具声明了 ``undo_fn`` 时，执行成功后会保存撤销快照。"""

    ok: bool
    message: str = ""
    data: Any = None
    error: str = ""
    undo_token: dict | None = None


@dataclass
class Tool:
    """一个可被 Decision 调用的工具（函数签名只接受槽位关键字参数，返回 ToolResult）。"""

    name: str
    description: str
    func: Callable[..., ToolResult]
    slots: tuple[Slot, ...] = ()
    read: bool = True
    scope: str | None = None
    hitl: bool = False
    snapshot: bool = False
    undo_fn: Callable[[dict], ToolResult] | None = None

    @property
    def is_write(self) -> bool:
        return not self.read

    @property
    def label(self) -> str:
        return self.description or self.name

    def slot_map(self) -> dict[str, Slot]:
        return {slot.name: slot for slot in self.slots}

    def missing_required(self, args: dict | None) -> list[str]:
        args = args or {}
        return [slot.name for slot in self.slots if slot.required and _is_empty(args.get(slot.name))]

    def to_catalog(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "write": self.is_write,
            "hitl": bool(self.hitl),
            "slots": [slot.to_catalog() for slot in self.slots],
        }

    def invoke(self, args: dict | None) -> ToolResult:
        """按槽位过滤后调用底层函数（多余键不会传入）。"""
        args = args or {}
        known = self.slot_map()
        bound = {key: value for key, value in args.items() if key in known}
        return self.func(**bound)


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict, tuple, set)):
        return len(value) == 0
    return False


def coerce_slot_value(slot: Slot, value: Any) -> tuple[Any, str | None]:
    """按槽位声明校验并归一化单个值，返回 ``(归一化值, 错误信息)``。

    - 枚举：先精确匹配，再大小写不敏感匹配；
    - string：接受 str / int / float（拒绝 bool、list、dict）；
    - integer / number：接受数字或数字字符串（拒绝 bool）；
    - boolean：接受 bool / 0,1 / 中英文真假词。
    """
    if slot.enum:
        text = str(value).strip()
        for allowed in slot.enum:
            if text == allowed:
                return allowed, None
        for allowed in slot.enum:
            if text.lower() == str(allowed).lower():
                return allowed, None
        return None, f"取值必须是 {list(slot.enum)} 之一"

    kind = slot.type
    if kind == "string":
        if isinstance(value, bool):
            return None, "必须是字符串"
        if isinstance(value, (str, int, float)):
            return str(value), None
        return None, "必须是字符串"
    if kind == "integer":
        if isinstance(value, bool):
            return None, "必须是整数"
        if isinstance(value, int):
            return value, None
        if isinstance(value, float):
            return (int(value), None) if value.is_integer() else (None, "必须是整数")
        if isinstance(value, str):
            try:
                return int(value.strip()), None
            except ValueError:
                return None, "必须是整数"
        return None, "必须是整数"
    if kind == "number":
        if isinstance(value, bool):
            return None, "必须是数字"
        if isinstance(value, (int, float)):
            return float(value), None
        if isinstance(value, str):
            try:
                return float(value.strip()), None
            except ValueError:
                return None, "必须是数字"
        return None, "必须是数字"
    if kind == "boolean":
        if isinstance(value, bool):
            return value, None
        if isinstance(value, int) and value in (0, 1):
            return bool(value), None
        text = str(value).strip().lower()
        if text in _TRUE_WORDS:
            return True, None
        if text in _FALSE_WORDS:
            return False, None
        return None, "必须是布尔值（true/false 或 是/否）"
    return value, None


class ToolRegistry:
    """工具集合。名字全局唯一；``catalog()`` 输出给决策模型的工具目录。"""

    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> Tool:
        if tool.name in self._tools:
            raise ValueError(f"工具 {tool.name} 重复注册")
        if tool.undo_fn is not None and not callable(tool.undo_fn):
            raise TypeError(f"工具 {tool.name} 的 undo_fn 必须可调用")
        self._tools[tool.name] = tool
        return tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __iter__(self):
        return iter(self._tools.values())

    def __len__(self) -> int:
        return len(self._tools)

    def names(self) -> list[str]:
        return list(self._tools)

    def tools(self) -> list[Tool]:
        return list(self._tools.values())

    def catalog(self) -> list[dict]:
        return [tool.to_catalog() for tool in self._tools.values()]


def tool_group(
    *,
    name: str,
    description: str,
    slots: Sequence[Slot] = (),
    write: bool = False,
    scope: str | None = None,
    hitl: bool = False,
    snapshot: bool = False,
    undo: Callable[[dict], ToolResult] | None = None,
) -> Callable[[Callable[..., ToolResult]], Tool]:
    """装饰器：把普通函数声明为 Tool。

    示例::

        @tool_group(
            name="create_note",
            description="新建笔记",
            slots=(Slot("title", "笔记标题", required=True),),
            write=True,
            scope="notes:write",
            snapshot=True,
            undo=undo_create_note,
        )
        def create_note(title: str) -> ToolResult:
            ...
    """

    def decorator(func: Callable[..., ToolResult]) -> Tool:
        if not inspect.isfunction(func):
            raise TypeError("tool_group 只能装饰函数")
        return Tool(
            name=name,
            description=description,
            func=func,
            slots=tuple(slots),
            read=not write,
            scope=scope,
            hitl=hitl,
            snapshot=snapshot,
            undo_fn=undo,
        )

    return decorator

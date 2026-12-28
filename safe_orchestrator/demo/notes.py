"""示例业务域：内存笔记管理。

用 5 个工具演示编排框架会遇到的五类工具：

======  ========  ============  ==========  ===========  ====================================
工具     读/写     需要的权限     需要确认     可撤销       说明
======  ========  ============  ==========  ===========  ====================================
list_notes 只读    notes:read    否          否           列出/搜索笔记
get_note   只读    notes:read    否          否           查看一条笔记
create_note 写     notes:write   否          是           新建笔记（执行后可直接撤销）
update_note 写     notes:write   是          是           修改标题/正文（高风险写，走 HITL）
delete_note 写     notes:delete  是          是           删除笔记（高风险 + 独立权限）
======  ========  ============  ==========  ===========  ====================================
"""
from __future__ import annotations

import threading

from ..registry import Slot, Tool, ToolRegistry, ToolResult


class NoteStore:
    """线程安全的内存笔记存储。"""

    def __init__(self, seed: bool = True) -> None:
        self._lock = threading.Lock()
        self._notes: dict[str, dict] = {}
        self._next = 1
        if seed:
            self.create(title="购物清单", body="牛奶、鸡蛋、面包")
            self.create(title="周会纪要", body="周五评审改版方案")

    def create(self, *, title: str, body: str = "") -> dict:
        with self._lock:
            note_id = f"n{self._next}"
            self._next += 1
            note = {"id": note_id, "title": title, "body": body}
            self._notes[note_id] = note
            return dict(note)

    def get(self, note_id: str) -> dict | None:
        with self._lock:
            note = self._notes.get(note_id)
            return dict(note) if note is not None else None

    def list(self, keyword: str | None = None) -> list[dict]:
        with self._lock:
            notes = [dict(note) for note in self._notes.values()]
        if keyword:
            key = keyword.strip().lower()
            notes = [n for n in notes if key in n["title"].lower() or key in n["body"].lower()]
        return notes

    def update(self, note_id: str, *, title: str | None = None, body: str | None = None) -> dict | None:
        with self._lock:
            note = self._notes.get(note_id)
            if note is None:
                return None
            if title is not None:
                note["title"] = title
            if body is not None:
                note["body"] = body
            return dict(note)

    def delete(self, note_id: str) -> dict | None:
        with self._lock:
            note = self._notes.pop(note_id, None)
            return dict(note) if note is not None else None

    def restore(self, note: dict) -> None:
        """恢复一条被删除/修改前的笔记（撤销用）。"""
        with self._lock:
            self._notes[note["id"]] = dict(note)
            digits = str(note.get("id", ""))[1:]
            if digits.isdigit():
                self._next = max(self._next, int(digits) + 1)


def build_demo_registry(store: NoteStore | None = None) -> tuple[ToolRegistry, NoteStore]:
    """构造演示用工具注册表与笔记存储。"""
    store = store or NoteStore()

    def list_notes(keyword: str = "") -> ToolResult:
        notes = store.list(keyword or None)
        if not notes:
            return ToolResult(ok=True, data=[], message="没有找到笔记。")
        lines = [f"{note['id']}｜{note['title']}：{note['body']}" for note in notes]
        return ToolResult(ok=True, data=notes, message=f"共 {len(notes)} 条笔记：\n" + "\n".join(lines))

    def get_note(id: str) -> ToolResult:
        note = store.get(id)
        if note is None:
            return ToolResult(ok=False, error=f"笔记 {id} 不存在。")
        return ToolResult(ok=True, data=note, message=f"{note['id']}｜{note['title']}：{note['body']}")

    def create_note(title: str, body: str = "") -> ToolResult:
        note = store.create(title=title, body=body)
        return ToolResult(
            ok=True,
            data=note,
            message=f"已创建笔记 {note['id']}「{note['title']}」。",
            undo_token={"id": note["id"]},
        )

    def create_note_undo(token: dict) -> ToolResult:
        note = store.delete(str(token.get("id") or ""))
        if note is None:
            return ToolResult(ok=True, message="笔记已不存在，无需撤销。")
        return ToolResult(ok=True, message=f"已撤销创建，删除笔记 {note['id']}「{note['title']}」。")

    def update_note(id: str, title: str | None = None, body: str | None = None) -> ToolResult:
        before = store.get(id)
        if before is None:
            return ToolResult(ok=False, error=f"笔记 {id} 不存在。")
        if title is None and body is None:
            return ToolResult(ok=False, error="请至少提供要修改的标题或正文。")
        after = store.update(id, title=title, body=body) or before
        changed = []
        if title is not None:
            changed.append(f"标题改为「{after['title']}」")
        if body is not None:
            changed.append(f"正文改为「{after['body']}」")
        return ToolResult(
            ok=True,
            data={"before": before, "after": after},
            message=f"已更新笔记 {id}：" + "，".join(changed) + "。",
            undo_token={"before": before},
        )

    def update_note_undo(token: dict) -> ToolResult:
        before = token.get("before")
        if not isinstance(before, dict) or not before.get("id"):
            return ToolResult(ok=False, error="撤销快照不完整。")
        store.restore(before)
        return ToolResult(ok=True, message=f"已恢复笔记 {before['id']} 的原内容。")

    def delete_note(id: str) -> ToolResult:
        note = store.delete(id)
        if note is None:
            return ToolResult(ok=False, error=f"笔记 {id} 不存在。")
        return ToolResult(
            ok=True,
            data=note,
            message=f"已删除笔记 {note['id']}「{note['title']}」。",
            undo_token={"note": note},
        )

    def delete_note_undo(token: dict) -> ToolResult:
        note = token.get("note")
        if not isinstance(note, dict) or not note.get("id"):
            return ToolResult(ok=False, error="撤销快照不完整。")
        store.restore(note)
        return ToolResult(ok=True, message=f"已恢复笔记 {note['id']}「{note['title']}」。")

    tools = [
        Tool(
            name="list_notes",
            description="列出或搜索笔记",
            func=list_notes,
            slots=(Slot("keyword", "搜索关键词", required=False),),
            read=True,
            scope="notes:read",
        ),
        Tool(
            name="get_note",
            description="查看一条笔记",
            func=get_note,
            slots=(Slot("id", "笔记编号（如 n1）", required=True),),
            read=True,
            scope="notes:read",
        ),
        Tool(
            name="create_note",
            description="新建笔记",
            func=create_note,
            slots=(
                Slot("title", "笔记标题", required=True),
                Slot("body", "笔记正文", required=False),
            ),
            read=False,
            scope="notes:write",
            snapshot=True,
            undo_fn=create_note_undo,
        ),
        Tool(
            name="update_note",
            description="修改笔记的标题或正文",
            func=update_note,
            slots=(
                Slot("id", "笔记编号（如 n1）", required=True),
                Slot("title", "新的标题", required=False),
                Slot("body", "新的正文", required=False),
            ),
            read=False,
            scope="notes:write",
            hitl=True,
            snapshot=True,
            undo_fn=update_note_undo,
        ),
        Tool(
            name="delete_note",
            description="删除一条笔记",
            func=delete_note,
            slots=(Slot("id", "笔记编号（如 n1）", required=True),),
            read=False,
            scope="notes:delete",
            hitl=True,
            snapshot=True,
            undo_fn=delete_note_undo,
        ),
    ]
    return ToolRegistry(tools), store

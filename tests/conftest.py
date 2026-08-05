"""تجهيزات مشتركة للاختبارات.

أهمها تزييف تخزين تاريخ المحادثة (core/db.py): بعد ما صار كل رد من الوكيل يُسجَّل
بجدول conversation_turns، أي اختبار يمر على core.agent يلمس قاعدة البيانات — فنبدّل
الدالتين بمخزن بالذاكرة عشان الاختبارات تبقى بلا شبكة، ويقدر الاختبار يزرع محادثة
سابقة بسطر واحد (conversation.seed).
"""

import pytest


class FakeConversationStore:
    def __init__(self):
        self.turns: dict[int, list[dict]] = {}

    def seed(self, chat_id: int, turns: list[tuple[str, str]]) -> None:
        """يزرع محادثة سابقة: [(role, content), ...] بالترتيب الزمني."""
        self.turns[chat_id] = [{"role": role, "content": content} for role, content in turns]

    async def save(self, chat_id: int, role: str, content: str) -> None:
        self.turns.setdefault(chat_id, []).append({"role": role, "content": content})

    async def recent(self, chat_id: int, limit: int = 10) -> list[dict]:
        return self.turns.get(chat_id, [])[-limit:]


@pytest.fixture
def conversation(monkeypatch):
    from core import db

    store = FakeConversationStore()
    monkeypatch.setattr(db, "save_conversation_turn", store.save)
    monkeypatch.setattr(db, "get_recent_turns", store.recent)
    return store


@pytest.fixture(autouse=True)
def _offline_conversation_store(conversation):
    """يُفعَّل تلقائياً لكل اختبار: ما فيه استدعاء قاعدة بيانات حقيقي لتاريخ المحادثة."""
    return conversation

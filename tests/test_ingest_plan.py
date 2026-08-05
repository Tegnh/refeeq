"""اختبارات دورة حياة خطة الكورس المعلّقة (core/ingest.py).

الأعطال اللي تغطيها (كلها صارت فعلياً بالتشغيل):
- الخطة كانت بالذاكرة فقط: إعادة تشغيل بين عرض الخطة وضغط [اعتمد] = "ما عندي خطة".
- اسم كورس مكرر كان يفشل الاعتماد كله برسالة خطأ بدل ما يتفادى التصادم.
- فشل حفظ مصدر الملف كان يلغي كورساً أُنشئ فعلاً.
"""

import pytest

from core import db, ingest


@pytest.fixture(autouse=True)
def _clear_cache():
    ingest._pending.clear()
    yield
    ingest._pending.clear()


@pytest.fixture
def fake_store(monkeypatch):
    """تخزين خطط معلّقة في الذاكرة بدل قاعدة البيانات."""
    rows: dict[int, dict] = {}

    async def save(chat_id, plan):
        rows[chat_id] = {
            "chat_id": chat_id,
            "course_name": plan["course_name"],
            "lessons": plan["lessons"],
            "file_type": plan.get("file_type"),
            "telegram_file_id": plan.get("telegram_file_id"),
            "title": plan.get("title"),
            "extracted_text": plan.get("extracted_text"),
            "awaiting_edit": plan.get("awaiting_edit", False),
        }

    async def get(chat_id):
        return rows.get(chat_id)

    async def delete(chat_id):
        rows.pop(chat_id, None)

    monkeypatch.setattr(db, "save_pending_plan", save)
    monkeypatch.setattr(db, "get_pending_plan", get)
    monkeypatch.setattr(db, "delete_pending_plan", delete)
    return rows


PLAN = {
    "course_name": "Git و GitHub",
    "lessons": [{"lesson_no": 1, "title": "مقدمة", "minutes": 10}],
    "file_type": "pdf",
    "telegram_file_id": "abc",
    "title": "git.pdf",
    "extracted_text": "محتوى",
    "awaiting_edit": False,
}


async def test_plan_survives_process_restart(fake_store):
    """الخطة تُقرأ من قاعدة البيانات بعد ضياع كاش الذاكرة (إعادة تشغيل البوت)."""
    await ingest._store_plan(7, dict(PLAN))
    ingest._pending.clear()  # يحاكي إعادة تشغيل العملية

    assert await ingest.has_pending_plan(7) is True
    loaded = await ingest._load_plan(7)
    assert loaded["course_name"] == "Git و GitHub"
    assert loaded["extracted_text"] == "محتوى"


async def test_awaiting_edit_flag_persists(fake_store):
    """حالة "بانتظار ملاحظة التعديل" كمان تنجو من إعادة التشغيل."""
    await ingest._store_plan(7, dict(PLAN))
    assert await ingest.request_edit(7) is True
    ingest._pending.clear()

    assert await ingest.is_awaiting_edit(7) is True


async def test_cancel_clears_both_cache_and_store(fake_store):
    await ingest._store_plan(7, dict(PLAN))
    assert await ingest.cancel_plan(7) is True
    ingest._pending.clear()

    assert await ingest.has_pending_plan(7) is False
    assert await ingest.cancel_plan(7) is False


async def test_approve_avoids_duplicate_course_name(fake_store, monkeypatch):
    """اسم مكرر → ينشأ باسم مرقّم بدل ما يفشل الاعتماد (سبب INGEST_APPROVE_ERROR سابقاً)."""
    created: list[str] = []

    async def fake_list_courses():
        return [{"id": 1, "name": "Git و GitHub", "active": True}]

    async def fake_create_course(name):
        created.append(name)
        return {"id": 2, "name": name, "active": True}

    monkeypatch.setattr(db, "list_courses", fake_list_courses)
    monkeypatch.setattr(db, "create_course", fake_create_course)
    monkeypatch.setattr(db, "upsert_lessons", lambda rows: _noop())
    monkeypatch.setattr(db, "get_lessons_with_progress", lambda cid: _rows([{"id": 10}]))
    monkeypatch.setattr(db, "init_progress", lambda ids: _noop())
    monkeypatch.setattr(db, "update_settings", lambda fields: _noop())
    monkeypatch.setattr(db, "create_source", _fake_create_source)

    await ingest._store_plan(7, dict(PLAN))
    result = await ingest.approve_plan(7)

    assert created == ["Git و GitHub (2)"]
    assert result == {"name": "Git و GitHub (2)", "count": 1}
    assert await ingest.has_pending_plan(7) is False


async def test_approve_failure_restores_pending_plan(fake_store, monkeypatch):
    """فشل قاعدة البيانات أثناء الاعتماد → الخطة ترجع معلّقة عشان يعيد المحاولة."""
    async def fake_list_courses():
        return []

    async def failing_create(name):
        raise db.DbError("create_course")

    monkeypatch.setattr(db, "list_courses", fake_list_courses)
    monkeypatch.setattr(db, "create_course", failing_create)

    await ingest._store_plan(7, dict(PLAN))
    with pytest.raises(db.DbError):
        await ingest.approve_plan(7)

    ingest._pending.clear()
    assert await ingest.has_pending_plan(7) is True


async def test_source_save_failure_does_not_lose_created_course(fake_store, monkeypatch):
    """create_source يفشل (جدول sources ناقص) → الكورس يبقى منشأً ونشطاً."""
    async def fake_list_courses():
        return []

    async def fake_create_course(name):
        return {"id": 3, "name": name, "active": True}

    async def failing_source(**kwargs):
        raise db.DbError("create_source")

    monkeypatch.setattr(db, "list_courses", fake_list_courses)
    monkeypatch.setattr(db, "create_course", fake_create_course)
    monkeypatch.setattr(db, "upsert_lessons", lambda rows: _noop())
    monkeypatch.setattr(db, "get_lessons_with_progress", lambda cid: _rows([{"id": 11}]))
    monkeypatch.setattr(db, "init_progress", lambda ids: _noop())
    monkeypatch.setattr(db, "update_settings", lambda fields: _noop())
    monkeypatch.setattr(db, "create_source", failing_source)

    await ingest._store_plan(7, dict(PLAN))
    result = await ingest.approve_plan(7)

    assert result["name"] == "Git و GitHub"


async def _noop():
    return None


async def _rows(rows):
    return rows


async def _fake_create_source(**kwargs):
    return {"id": 1}

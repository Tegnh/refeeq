"""اختبارات قفل النسخة الواحدة (core/lock.py) — الحارس ضد TelegramConflictError.

السيناريوهات الحقيقية اللي صارت بالتشغيل: نسخة Railway قديمة ما ماتت + نسخة
جديدة، فالاثنتان تنادين getUpdates وتردّان على نفس الرسالة مرتين. الاختبارات
هنا تغطي القرارات الثلاثة: قفل حر (نأخذه)، قفل حيّ (ننتظر)، قفل ميت (نتسلّمه).
"""

from datetime import datetime, timedelta

import pytest

from core import db, lock
from core.settings import settings


def _now() -> datetime:
    return datetime.now(settings.tz)


@pytest.fixture
def taken(monkeypatch):
    """يسجّل محاولات take_bot_lock ويخليها تنجح."""
    calls: list[dict] = []

    async def fake_take(instance_id, hostname, previous_instance_id, now):
        calls.append({"instance_id": instance_id, "previous": previous_instance_id})
        return True

    monkeypatch.setattr(db, "take_bot_lock", fake_take)
    return calls


async def test_free_lock_is_acquired(monkeypatch, taken):
    """قفل بلا حامل → النسخة تأخذه فوراً."""
    async def fake_get():
        return {"id": 1, "instance_id": None, "hostname": None, "heartbeat_at": None}

    monkeypatch.setattr(db, "get_bot_lock", fake_get)

    instance = lock.InstanceLock()
    assert await instance.acquire(wait=False) is True
    assert instance.held is True
    assert taken[0]["previous"] is None


async def test_live_holder_blocks_second_instance(monkeypatch, taken):
    """نبضة حديثة من نسخة ثانية → ما نأخذ القفل (وما نلمس getUpdates أصلاً)."""
    async def fake_get():
        return {
            "id": 1, "instance_id": "other-instance", "hostname": "railway/1",
            "heartbeat_at": (_now() - timedelta(seconds=10)).isoformat(),
        }

    monkeypatch.setattr(db, "get_bot_lock", fake_get)

    instance = lock.InstanceLock()
    assert await instance.acquire(wait=False) is False
    assert instance.held is False
    assert taken == []  # ما حاولنا نسحبه من نسخة حيّة


async def test_stale_holder_is_taken_over(monkeypatch, taken):
    """نبضة أقدم من المهلة (نسخة ماتت بدون تحرير) → نتسلّم القفل بشرط اسم الحامل السابق."""
    async def fake_get():
        return {
            "id": 1, "instance_id": "dead-instance", "hostname": "railway/0",
            "heartbeat_at": (_now() - timedelta(seconds=lock.LEASE_SECONDS + 30)).isoformat(),
        }

    monkeypatch.setattr(db, "get_bot_lock", fake_get)

    instance = lock.InstanceLock()
    assert await instance.acquire(wait=False) is True
    assert taken[0]["previous"] == "dead-instance"  # تحديث مشروط، ما يدهس نسخة رجعت للحياة


async def test_missing_lock_table_degrades_without_blocking(monkeypatch):
    """جدول bot_lock غير موجود (سكيما ما انترقّت) → نكمل بدون قفل بدل ما نعطّل البوت."""
    async def fake_get():
        raise db.DbError("get_bot_lock")

    monkeypatch.setattr(db, "get_bot_lock", fake_get)

    instance = lock.InstanceLock()
    assert await instance.acquire(wait=False) is True
    assert instance.enabled is False
    assert instance.held is False


async def test_lost_lock_triggers_shutdown_callback(monkeypatch):
    """نبضة رجعت False (نسخة ثانية تسلّمت) → نستدعي on_lost عشان نوقف الاستقبال."""
    monkeypatch.setattr(lock, "HEARTBEAT_SECONDS", 0.01)

    async def fake_heartbeat(instance_id, now):
        return False

    monkeypatch.setattr(db, "heartbeat_bot_lock", fake_heartbeat)

    instance = lock.InstanceLock()
    instance.held = True
    lost: list[bool] = []
    instance.start_heartbeat(on_lost=lambda: lost.append(True))

    for _ in range(50):
        if lost:
            break
        await __import__("asyncio").sleep(0.01)

    assert lost == [True]
    assert instance.held is False

import pytest
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

from core import calendar as gcal
from core import db


@pytest.mark.asyncio
async def test_create_scheduled_job_with_event_id(monkeypatch):
    mock_execute = AsyncMock()
    mock_execute.return_value.data = [{"id": 100, "event_id": 42}]
    
    mock_client = MagicMock()
    mock_client.from_().insert.return_value = "query"
    
    monkeypatch.setattr(db, "get_client", lambda: mock_client)
    monkeypatch.setattr(db, "_execute", mock_execute)

    now = datetime.now()
    res = await db.create_scheduled_job(fire_at=now, job_type="reminder", payload={"foo": "bar"}, event_id=42)

    assert res["id"] == 100
    mock_client.from_().insert.assert_called_once_with({
        "fire_at": now.isoformat(),
        "type": "reminder",
        "payload": {"foo": "bar"},
        "event_id": 42,
    })


@pytest.mark.asyncio
async def test_delete_scheduled_jobs_for_event(monkeypatch):
    mock_execute = AsyncMock()
    mock_client = MagicMock()
    
    # Mocking chained postgrest methods
    query_mock = MagicMock()
    mock_client.from_().delete.return_value = query_mock
    query_mock.eq.return_value = query_mock
    
    monkeypatch.setattr(db, "get_client", lambda: mock_client)
    monkeypatch.setattr(db, "_execute", mock_execute)

    await db.delete_scheduled_jobs_for_event(event_id=42)

    mock_client.from_.assert_called_with("scheduled_jobs")
    # Verify eq calls included event_id = 42
    query_mock.eq.assert_any_call("event_id", 42)


@pytest.mark.asyncio
async def test_execute_call_required_raises_calendar_error(monkeypatch):
    async def fake_execute_call(build_req, ignore_statuses=frozenset()):
        return None

    monkeypatch.setattr(gcal, "_execute_call", fake_execute_call)

    with pytest.raises(gcal.CalendarError, match="استدعاء Google رجّع فارغاً بدون خطأ"):
        await gcal._execute_call_required(lambda service: None)

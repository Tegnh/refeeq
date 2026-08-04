"""تقويم Google عبر google-api-python-client.

مصادقة OAuth تصير مرة واحدة محلياً (scripts/google_auth.py يولّد refresh_token
يُحفظ في .env). على الخادم، Credentials تُبنى مباشرة من refresh_token المحفوظ
وتُجدَّد access token تلقائياً عند الحاجة (google-auth تتكفّل بهذا داخلياً قبل
كل طلب) — بلا أي تدخل بشري بعد إعداد أول مرة.

كل دالة هنا synchronous من ناحية مكتبة Google (لا تدعم async)، فنشغّلها في
Thread عبر asyncio.to_thread عشان ما توقف حلقة الأحداث.
"""

import asyncio
import logging
from datetime import datetime, timedelta

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from core import db
from core.settings import settings

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/calendar"]
TOKEN_URI = "https://oauth2.googleapis.com/token"
_RRULE_BYDAY = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]  # فهرسها = date.weekday()

_service = None


class CalendarError(Exception):
    """فشل استدعاء لتقويم Google (التفاصيل في اللوق)، أو الميزة غير مُعدّة."""


class CalendarNotConfigured(CalendarError):
    """لا توجد بيانات اعتماد Google محفوظة بعد — شغّل scripts/google_auth.py."""


def _get_service():
    global _service
    if _service is not None:
        return _service

    if not settings.google_configured:
        raise CalendarNotConfigured(
            "تقويم Google غير مربوط. شغّل: python -m scripts.google_auth"
        )

    creds = Credentials(
        token=None,
        refresh_token=settings.google_refresh_token,
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        token_uri=TOKEN_URI,
        scopes=SCOPES,
    )
    try:
        creds.refresh(Request())
    except RefreshError as exc:
        logger.error("فشل تجديد توكن Google Calendar: %s", exc)
        raise CalendarError(
            "توكن Google Calendar لم يعد صالحاً. شغّل: python -m scripts.google_auth"
        ) from exc

    _service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    return _service


async def create_event(
    title: str,
    start_at: datetime,
    end_at: datetime,
    recurrence: list[str] | None = None,
    description: str | None = None,
) -> dict:
    """ينشئ حدثاً واحداً في Google Calendar. يرجع {"id", "html_link"}."""

    def _call() -> dict:
        service = _get_service()
        body = {
            "summary": title,
            "start": {"dateTime": start_at.isoformat(), "timeZone": settings.timezone_name},
            "end": {"dateTime": end_at.isoformat(), "timeZone": settings.timezone_name},
        }
        if recurrence:
            body["recurrence"] = recurrence
        if description:
            body["description"] = description
        return service.events().insert(calendarId=settings.google_calendar_id, body=body).execute()

    try:
        event = await asyncio.to_thread(_call)
    except HttpError as exc:
        logger.error("فشل إنشاء حدث تقويم '%s': %s", title, exc)
        raise CalendarError("create_event failed") from exc

    return {"id": event["id"], "html_link": event.get("htmlLink")}


async def update_event(event_id: str, **fields) -> dict:
    """يحدّث حقولاً في حدث موجود (summary/start/end/...) بصيغة Google Calendar API مباشرة."""

    def _call() -> dict:
        service = _get_service()
        return service.events().patch(
            calendarId=settings.google_calendar_id, eventId=event_id, body=fields,
        ).execute()

    try:
        event = await asyncio.to_thread(_call)
    except HttpError as exc:
        logger.error("فشل تحديث حدث تقويم id=%s: %s", event_id, exc)
        raise CalendarError("update_event failed") from exc

    return {"id": event["id"], "html_link": event.get("htmlLink")}


async def delete_event(event_id: str) -> None:
    def _call() -> None:
        service = _get_service()
        service.events().delete(calendarId=settings.google_calendar_id, eventId=event_id).execute()

    try:
        await asyncio.to_thread(_call)
    except HttpError as exc:
        logger.error("فشل حذف حدث تقويم id=%s: %s", event_id, exc)
        raise CalendarError("delete_event failed") from exc


async def list_events(time_min: datetime, time_max: datetime) -> list[dict]:
    """يرجع الأحداث بين وقتين، مرتبة زمنياً. [{"id","title","start_at","html_link"}]."""

    def _call() -> dict:
        service = _get_service()
        return service.events().list(
            calendarId=settings.google_calendar_id,
            timeMin=time_min.isoformat(),
            timeMax=time_max.isoformat(),
            singleEvents=True,
            orderBy="startTime",
        ).execute()

    try:
        result = await asyncio.to_thread(_call)
    except HttpError as exc:
        logger.error("فشل جلب أحداث التقويم: %s", exc)
        raise CalendarError("list_events failed") from exc

    events = []
    for item in result.get("items", []):
        start = item.get("start", {}).get("dateTime") or item.get("start", {}).get("date")
        if not start:
            continue
        events.append({
            "id": item["id"],
            "title": item.get("summary") or "بدون عنوان",
            "start_at": datetime.fromisoformat(start),
            "html_link": item.get("htmlLink"),
        })
    return events


async def create_events(
    title: str,
    schedule: list[dict],
    duration_minutes: int,
    repeat: str,
    linked_type: str = "manual",
    linked_id: int | None = None,
) -> list[dict]:
    """ينشئ حدثاً واحداً أو أكثر (حسب عدد إدخالات schedule) ويسجّل كل واحد في
    calendar_events. كل إدخال schedule بصيغة {"date": "YYYY-MM-DD", "time": "HH:MM"}.
    repeat="weekly" يضيف RRULE أسبوعي على نفس يوم الأسبوع لكل إدخال.
    يرجع [{"title", "start_at", "html_link"}, ...].
    """
    results = []
    for entry in schedule:
        start_at = datetime.fromisoformat(f"{entry['date']}T{entry['time']}").replace(tzinfo=settings.tz)
        end_at = start_at + timedelta(minutes=duration_minutes)

        recurrence = None
        if repeat == "weekly":
            byday = _RRULE_BYDAY[start_at.weekday()]
            recurrence = [f"RRULE:FREQ=WEEKLY;BYDAY={byday}"]

        event = await create_event(title, start_at, end_at, recurrence=recurrence)
        await db.create_calendar_event_row(
            google_event_id=event["id"],
            title=title,
            start_at=start_at,
            end_at=end_at,
            linked_type=linked_type,
            linked_id=linked_id,
        )
        results.append({"title": title, "start_at": start_at, "html_link": event["html_link"]})

    return results

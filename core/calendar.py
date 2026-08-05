"""تقويم Google عبر google-api-python-client.

المصادقة: OAuth تصير مرة واحدة محلياً (scripts/google_auth.py يفتح متصفح
ويطبع refresh_token)، ثم تُحفظ داخل settings.google_refresh_token عبر أمر
/link_calendar — لا env vars لهذا التوكن، عشان تصير إعادة الربط ممكنة من
داخل البوت بدون إعادة نشر. access token يتجدد صراحة قبل كل عملية عبر
google.auth.transport.requests.Request + creds.refresh().

كل استدعاء فعلي لـ Google يمر عبر _execute_call: يبني service بتوكن مجدَّد،
ينفّذ العملية في Thread (مكتبة Google synchronous)، يصنّف أي HttpError حسب
status/reason، ويعيد محاولة واحدة تلقائياً للأخطاء المؤقتة بعد مهلة قصيرة.
"""

import asyncio
import json
import logging
from datetime import datetime, timedelta

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from bot import texts
from core import db
from core.settings import settings

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/calendar"]
TOKEN_URI = "https://oauth2.googleapis.com/token"
_RRULE_BYDAY = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]  # فهرسها = date.weekday()
_TRANSIENT_RETRY_DELAY_SECONDS = 2


class CalendarError(Exception):
    """فشل استدعاء لتقويم Google (التفاصيل الكاملة تُسجَّل عبر log.exception)."""


class CalendarNotConfigured(CalendarError):
    """لا توجد بيانات اعتماد كافية بعد — شغّل scripts/google_auth.py ثم /link_calendar."""


class CalendarAuthError(CalendarError):
    """توكن غير صالح/منتهي (401 أو authError) — يحتاج إعادة ربط عبر /link_calendar."""


class CalendarTransientError(CalendarError):
    """خطأ مؤقت (429/403 rateLimit أو 5xx) — إعادة محاولة لاحقة غالباً تنجح."""


class CalendarValidationError(CalendarError):
    """خطأ 400: بيانات الحدث نفسها غير صالحة."""

    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.field = field


def _classify_http_error(exc: HttpError) -> CalendarError:
    status = exc.resp.status if exc.resp is not None else None
    body = exc.content if isinstance(exc.content, bytes) else str(exc.content or b"").encode()
    body_text = body.decode("utf-8", errors="replace")

    reason = ""
    try:
        errors = json.loads(body_text).get("error", {}).get("errors") or []
        if errors:
            reason = errors[0].get("reason", "")
    except (json.JSONDecodeError, AttributeError):
        pass

    if status == 401 or reason == "authError":
        return CalendarAuthError(body_text)
    if status == 429 or (status == 403 and reason == "rateLimitExceeded") or (status is not None and status >= 500):
        return CalendarTransientError(body_text)
    if status == 400:
        return CalendarValidationError(body_text)
    return CalendarError(body_text)


async def _build_service():
    """يبني عميل Google Calendar API بتوكن مجدَّد. لا يخزّن أي شيء بذاكرة العملية —
    التوكن يُقرأ من قاعدة البيانات في كل مرة عشان /link_calendar ينعكس فوراً."""
    if not settings.google_app_configured:
        raise CalendarNotConfigured("بيانات تطبيق Google (client_id/secret) ناقصة بالإعدادات.")

    settings_row = await db.get_settings_row()
    refresh_token = settings_row.get("google_refresh_token")
    if not refresh_token:
        raise CalendarNotConfigured(
            "تقويم Google ما مربوط بعد. شغّل: python -m scripts.google_auth ثم أرسل /link_calendar <التوكن>."
        )

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        token_uri=TOKEN_URI,
        scopes=SCOPES,
    )

    try:
        await asyncio.to_thread(creds.refresh, Request())
    except RefreshError as exc:
        logger.exception("فشل تجديد توكن Google Calendar")
        raise CalendarAuthError(str(exc)) from exc

    if creds.refresh_token and creds.refresh_token != refresh_token:
        # نادر: Google يرجّع أحياناً رِفريش توكن جديد عند التجديد — نحفظه فوراً
        # عشان ما ينقطع الربط لاحقاً.
        await db.update_settings({"google_refresh_token": creds.refresh_token})
        logger.info("تحدّث رِفريش توكن Google Calendar بعد تجديد ناجح")

    return build("calendar", "v3", credentials=creds, cache_discovery=False)


async def _execute_call_required(build_request) -> dict:
    """مثل _execute_call بدون ignore_statuses — النتيجة دايماً dict لأن الاستثناء
    يُرفع بدل ما يرجّع None. تستخدمها العمليات اللي لازم ترجّع بيانات الحدث."""
    result = await _execute_call(build_request)
    if result is None:
        raise CalendarError("استدعاء Google رجّع فارغاً بدون خطأ")
    return result


async def _execute_call(build_request, ignore_statuses: frozenset[int] = frozenset()) -> dict | None:
    """ينفّذ عملية Google Calendar. build_request(service) يرجع طلباً غير منفّذ.
    ignore_statuses: أكواد HTTP تُعامَل كنجاح صامت (مثل 404/410 عند حذف حدث محذوف مسبقاً)."""
    service = await _build_service()

    def _run():
        return build_request(service).execute()

    for attempt in (1, 2):
        try:
            return await asyncio.to_thread(_run)
        except HttpError as exc:
            status = exc.resp.status if exc.resp is not None else None
            if status in ignore_statuses:
                return None
            logger.exception("فشل استدعاء Google Calendar (محاولة %d)", attempt)
            classified = _classify_http_error(exc)
            if attempt == 2 or not isinstance(classified, CalendarTransientError):
                raise classified from exc
            await asyncio.sleep(_TRANSIENT_RETRY_DELAY_SECONDS)


def _event_body(
    title: str, start_at: datetime, end_at: datetime,
    recurrence: list[str] | None, description: str | None, location: str | None,
) -> dict:
    body: dict[str, object] = {
        "summary": title,
        "start": {"dateTime": start_at.isoformat(), "timeZone": settings.timezone_name},
        "end": {"dateTime": end_at.isoformat(), "timeZone": settings.timezone_name},
    }
    if recurrence:
        body["recurrence"] = recurrence
    if description:
        body["description"] = description
    if location:
        body["location"] = location
    return body


async def _insert_google_event(
    title: str, start_at: datetime, end_at: datetime,
    recurrence: list[str] | None, description: str | None, location: str | None,
) -> dict:
    return await _execute_call_required(
        lambda service: service.events().insert(
            calendarId=settings.google_calendar_id,
            body=_event_body(title, start_at, end_at, recurrence, description, location),
        )
    )


async def _resync_reminders(row: dict) -> None:
    """يعيد بناء صفوف scheduled_jobs (type='reminder') لحدث معيّن من reminder_minutes
    الحالية — تُستدعى بعد أي إنشاء/تعديل يمس الموعد أو قائمة التذكيرات."""
    await db.delete_scheduled_jobs_for_event(row["id"])
    if row.get("deleted_at"):
        return

    start_at = datetime.fromisoformat(row["start_at"])
    now = datetime.now(settings.tz)
    for minutes_before in row.get("reminder_minutes") or []:
        fire_at = start_at - timedelta(minutes=minutes_before)
        if fire_at <= now:
            continue  # الوقت فات، ما فيه فايدة نجدول تذكيراً بالماضي
        await db.create_scheduled_job(
            fire_at=fire_at,
            job_type="reminder",
            event_id=row["id"],
            payload={
                "calendar_event_id": row["id"],
                "title": row["title"],
                "start_at": row["start_at"],
                "minutes_before": minutes_before,
            },
        )


async def create_events(
    title: str,
    schedule: list[dict],
    duration_minutes: int,
    repeat: str,
    linked_type: str = "manual",
    linked_id: int | None = None,
    description: str | None = None,
    location: str | None = None,
    reminder_minutes: list[int] | None = None,
) -> list[dict]:
    """ينشئ حدثاً واحداً أو أكثر (حسب عدد إدخالات schedule)، كل واحد على Google
    والصف المحلي معاً. صف calendar_events يُنشأ بحالة 'pending' قبل استدعاء Google
    وتُحدَّث حالته بعد النتيجة — فلو فشل الاستدعاء يبقى صف يسجّل الفشل (sync_status/
    sync_error) بدل ما تختفي محاولة الإنشاء بصمت. يرجع [{"title","start_at","html_link"}, ...].
    """
    reminder_minutes = reminder_minutes or []
    results = []
    for entry in schedule:
        start_at = datetime.fromisoformat(f"{entry['date']}T{entry['time']}").replace(tzinfo=settings.tz)
        end_at = start_at + timedelta(minutes=duration_minutes)

        recurrence_str = None
        recurrence_list = None
        if repeat == "weekly":
            byday = _RRULE_BYDAY[start_at.weekday()]
            recurrence_str = f"RRULE:FREQ=WEEKLY;BYDAY={byday}"
            recurrence_list = [recurrence_str]

        row = await db.create_calendar_event_row(
            title=title, start_at=start_at, end_at=end_at,
            linked_type=linked_type, linked_id=linked_id,
            description=description, location=location,
            reminder_minutes=reminder_minutes, recurrence=recurrence_str,
        )

        try:
            event = await _insert_google_event(title, start_at, end_at, recurrence_list, description, location)
        except CalendarError as exc:
            await db.update_calendar_event_row(row["id"], {
                "sync_status": "failed", "sync_error": str(exc)[:2000],
            })
            raise

        updated_row = await db.update_calendar_event_row(row["id"], {
            "google_event_id": event["id"], "sync_status": "synced", "sync_error": None,
        })
        await _resync_reminders(updated_row)
        results.append({"title": title, "start_at": start_at, "html_link": event.get("htmlLink")})

    return results


async def update_event(db_event: dict, **changes) -> dict:
    """يحدّث حقلاً واحداً أو أكثر لحدث موجود، على Google والصف المحلي معاً بدون
    المساس ببقية الحقول. المفاتيح المدعومة في changes: title, description, location,
    start_at (datetime), end_at (datetime), repeat ("none"|"weekly"), reminder_minutes.
    يرجع الصف المحلي بعد التحديث."""
    google_event_id = db_event.get("google_event_id")
    if not google_event_id:
        raise CalendarValidationError(
            "الحدث ما اكتمل إنشاؤه بتقويم Google (فشل سابق) — احذفه وأنشئه من جديد."
        )

    start_at = changes.get("start_at") or datetime.fromisoformat(db_event["start_at"])
    if "end_at" in changes:
        end_at = changes["end_at"]
    elif "start_at" in changes:
        duration = datetime.fromisoformat(db_event["end_at"]) - datetime.fromisoformat(db_event["start_at"])
        end_at = start_at + duration
    else:
        end_at = datetime.fromisoformat(db_event["end_at"])

    recurrence_str = db_event.get("recurrence")
    recurrence_list: list[str] | None = None
    if "repeat" in changes:
        if changes["repeat"] == "weekly":
            byday = _RRULE_BYDAY[start_at.weekday()]
            recurrence_str = f"RRULE:FREQ=WEEKLY;BYDAY={byday}"
            recurrence_list = [recurrence_str]
        else:
            recurrence_str = None
            recurrence_list = []  # Google يتطلب قائمة فاضية صراحة لإلغاء التكرار
    elif recurrence_str:
        recurrence_list = [recurrence_str]

    body: dict = {}
    if "title" in changes:
        body["summary"] = changes["title"]
    if "description" in changes:
        body["description"] = changes["description"]
    if "location" in changes:
        body["location"] = changes["location"]
    if "start_at" in changes or "end_at" in changes:
        body["start"] = {"dateTime": start_at.isoformat(), "timeZone": settings.timezone_name}
        body["end"] = {"dateTime": end_at.isoformat(), "timeZone": settings.timezone_name}
    if "repeat" in changes:
        body["recurrence"] = recurrence_list

    try:
        await _execute_call(
            lambda service: service.events().patch(
                calendarId=settings.google_calendar_id, eventId=google_event_id, body=body,
            )
        )
    except CalendarError as exc:
        await db.update_calendar_event_row(db_event["id"], {
            "sync_status": "failed", "sync_error": str(exc)[:2000],
        })
        raise

    db_fields = {"sync_status": "synced", "sync_error": None}
    for key in ("title", "description", "location"):
        if key in changes:
            db_fields[key] = changes[key]
    if "start_at" in changes or "end_at" in changes:
        db_fields["start_at"] = start_at.isoformat()
        db_fields["end_at"] = end_at.isoformat()
    if "repeat" in changes:
        db_fields["recurrence"] = recurrence_str
    if "reminder_minutes" in changes:
        db_fields["reminder_minutes"] = changes["reminder_minutes"]

    updated_row = await db.update_calendar_event_row(db_event["id"], db_fields)

    if "start_at" in changes or "reminder_minutes" in changes:
        await _resync_reminders(updated_row)

    return updated_row


async def delete_event(db_event: dict) -> None:
    """حذف ناعم محلياً + حذف فعلي من Google. حذف حدث محذوف مسبقاً من طرف Google
    (404/410) يُعامَل كنجاح (idempotent) بدل خطأ."""
    google_event_id = db_event.get("google_event_id")
    if google_event_id:
        try:
            await _execute_call(
                lambda service: service.events().delete(
                    calendarId=settings.google_calendar_id, eventId=google_event_id,
                ),
                ignore_statuses=frozenset({404, 410}),
            )
        except CalendarError as exc:
            await db.update_calendar_event_row(db_event["id"], {
                "sync_status": "failed", "sync_error": str(exc)[:2000],
            })
            raise

    await db.soft_delete_calendar_event_row(db_event["id"])
    await db.delete_scheduled_jobs_for_event(db_event["id"])


async def restore_event(db_event: dict) -> dict:
    """يسترجع حدثاً محذوفاً ناعماً: الحذف الأصلي كان حذفاً حقيقياً بـ Google فيُعاد
    إنشاؤه هناك من جديد (لا يوجد استرجاع API موثوق)، ويُصفَّر deleted_at محلياً."""
    start_at = datetime.fromisoformat(db_event["start_at"])
    end_at = datetime.fromisoformat(db_event["end_at"])
    recurrence_list = [db_event["recurrence"]] if db_event.get("recurrence") else None

    try:
        event = await _insert_google_event(
            db_event["title"], start_at, end_at, recurrence_list,
            db_event.get("description"), db_event.get("location"),
        )
    except CalendarError as exc:
        await db.update_calendar_event_row(db_event["id"], {
            "sync_status": "failed", "sync_error": str(exc)[:2000],
        })
        raise

    updated_row = await db.update_calendar_event_row(db_event["id"], {
        "google_event_id": event["id"], "deleted_at": None,
        "sync_status": "synced", "sync_error": None,
    })
    await _resync_reminders(updated_row)
    return updated_row


async def list_events(time_min: datetime, time_max: datetime) -> list[dict]:
    """يرجع الأحداث بين وقتين من Google مباشرة (مصدر الحقيقة للعرض)، مرتبة زمنياً.
    [{"id","title","start_at","html_link"}]."""
    result = await _execute_call_required(
        lambda service: service.events().list(
            calendarId=settings.google_calendar_id,
            timeMin=time_min.isoformat(),
            timeMax=time_max.isoformat(),
            singleEvents=True,
            orderBy="startTime",
        )
    )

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


async def link_account(refresh_token: str) -> None:
    """يتحقق من رِفريش توكن جديد (من scripts/google_auth.py) بمحاولة تجديده فعلياً،
    ثم يحفظه بقاعدة البيانات. تستخدمها /link_calendar لإعادة الربط من داخل البوت
    بدون تعديل متغيرات بيئة أو إعادة نشر."""
    if not settings.google_app_configured:
        raise CalendarNotConfigured("بيانات تطبيق Google (client_id/secret) ناقصة بالإعدادات.")

    creds = Credentials(
        token=None, refresh_token=refresh_token,
        client_id=settings.google_client_id, client_secret=settings.google_client_secret,
        token_uri=TOKEN_URI, scopes=SCOPES,
    )
    try:
        await asyncio.to_thread(creds.refresh, Request())
    except RefreshError as exc:
        logger.exception("فشل التحقق من رِفريش توكن جديد عبر /link_calendar")
        raise CalendarAuthError(str(exc)) from exc

    await db.update_settings({"google_refresh_token": refresh_token})
    logger.info("تم ربط/إعادة ربط تقويم Google بنجاح عبر /link_calendar")


async def send_event_reminder(bot, job: dict) -> None:
    """ينفّذ مهمة scheduled_jobs بنوع 'reminder' — يرسل رسالة تذكير بحدث تقويم قادم."""
    payload = job["payload"]
    start_at = datetime.fromisoformat(payload["start_at"])
    text = texts.CALENDAR_REMINDER.format(
        title=payload["title"], time=start_at.strftime("%H:%M"), minutes=payload["minutes_before"],
    )
    await bot.send_message(settings.my_chat_id, text)

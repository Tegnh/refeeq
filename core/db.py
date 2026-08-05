"""طبقة الوصول لقاعدة البيانات: Supabase عبر PostgREST.

كل استدعاء خارجي يمر عبر _execute التي تسجّل الخطأ وترفع DbError موحّد.
"""

import logging
from datetime import date, datetime, timedelta

from postgrest import AsyncPostgrestClient
from postgrest.exceptions import APIError

from core.settings import settings

logger = logging.getLogger(__name__)

_client: AsyncPostgrestClient | None = None


class DbError(Exception):
    """فشل استدعاء لقاعدة البيانات (التفاصيل في اللوق)."""


def get_client() -> AsyncPostgrestClient:
    global _client
    if _client is None:
        _client = AsyncPostgrestClient(
            f"{settings.supabase_url}/rest/v1",
            headers={
                "apikey": settings.supabase_key,
                "Authorization": f"Bearer {settings.supabase_key}",
            },
        )
    return _client


async def close() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def _execute(query, op: str):
    try:
        return await query.execute()
    except APIError as exc:
        logger.error("خطأ من PostgREST في العملية %s: %s", op, exc)
        raise DbError(op) from exc
    except Exception as exc:
        logger.error("خطأ اتصال في العملية %s: %s", op, exc)
        raise DbError(op) from exc


# ---------- settings ----------

async def get_settings_row() -> dict:
    res = await _execute(
        get_client().from_("settings").select("*").eq("id", 1).single(),
        "get_settings_row",
    )
    return res.data


async def update_settings(fields: dict) -> None:
    await _execute(
        get_client().from_("settings").update(fields).eq("id", 1),
        "update_settings",
    )


# ---------- streaks ----------

async def get_streak_row() -> dict:
    res = await _execute(
        get_client().from_("streaks").select("*").eq("id", 1).single(),
        "get_streak_row",
    )
    return res.data


async def register_activity(today: date) -> dict:
    """تسجيل يوم نشاط: يزيد الستريك أو يعيده حسب آخر يوم نشاط."""
    row = await get_streak_row()
    last = date.fromisoformat(row["last_active_date"]) if row["last_active_date"] else None
    if last == today:
        return row

    current = row["current_streak"] + 1 if last == today - timedelta(days=1) else 1
    fields = {
        "current_streak": current,
        "longest_streak": max(row["longest_streak"], current),
        "last_active_date": today.isoformat(),
    }
    await _execute(
        get_client().from_("streaks").update(fields).eq("id", 1),
        "register_activity",
    )
    row.update(fields)
    return row


def effective_streak(row: dict, today: date) -> int:
    """القيمة المعروضة: صفر إذا انقطع النشاط أكثر من يوم."""
    if not row["last_active_date"]:
        return 0
    last = date.fromisoformat(row["last_active_date"])
    return row["current_streak"] if last >= today - timedelta(days=1) else 0


# ---------- courses & lessons ----------

async def get_course(course_id: int) -> dict:
    res = await _execute(
        get_client().from_("courses").select("*").eq("id", course_id).single(),
        "get_course",
    )
    return res.data


async def get_lessons_with_progress(course_id: int) -> list[dict]:
    res = await _execute(
        get_client()
        .from_("lessons")
        .select("*, progress(status, sent_at, started_at, completed_at, skipped_at, answer_text, is_correct)")
        .eq("course_id", course_id)
        .order("lesson_no"),
        "get_lessons_with_progress",
    )
    return res.data


def lesson_status(lesson: dict) -> str:
    prog = lesson.get("progress") or []
    return prog[0]["status"] if prog else "pending"


async def get_next_pending_lesson(course_id: int) -> dict | None:
    for lesson in await get_lessons_with_progress(course_id):
        if lesson_status(lesson) == "pending":
            return lesson
    return None


async def get_lesson(lesson_id: int) -> dict | None:
    res = await _execute(
        get_client().from_("lessons").select("*").eq("id", lesson_id).maybe_single(),
        "get_lesson",
    )
    return res.data


async def get_current_started_lesson(course_id: int) -> dict | None:
    """آخر درس status=started (الأحدث حسب started_at) — تستخدمه تسليمات الملفات."""
    started = [
        lesson for lesson in await get_lessons_with_progress(course_id)
        if lesson_status(lesson) == "started"
    ]
    if not started:
        return None
    return max(started, key=lambda lesson: lesson["progress"][0]["started_at"])


async def get_awaiting_quiz_lesson(course_id: int, now: datetime) -> dict | None:
    """درس status=started، سؤاله جاء وقته (started_at + minutes + 5) وما جاوب عليه بعد."""
    for lesson in await get_lessons_with_progress(course_id):
        if lesson_status(lesson) != "started":
            continue
        prog = lesson["progress"][0]
        if prog.get("answer_text"):
            continue
        started_at = prog.get("started_at")
        if not started_at:
            continue
        due_at = datetime.fromisoformat(started_at) + timedelta(minutes=(lesson["minutes"] or 0) + 5)
        if now >= due_at:
            return lesson
    return None


# ---------- progress ----------

async def get_progress(lesson_id: int) -> dict | None:
    res = await _execute(
        get_client().from_("progress").select("*").eq("lesson_id", lesson_id).maybe_single(),
        "get_progress",
    )
    return res.data


async def set_progress(lesson_id: int, fields: dict) -> None:
    payload = {"lesson_id": lesson_id, **fields}
    await _execute(
        get_client().from_("progress").upsert(payload, on_conflict="lesson_id"),
        "set_progress",
    )


# ---------- scheduled_jobs ----------

async def create_scheduled_job(
    fire_at: datetime, job_type: str, payload: dict, event_id: int | None = None,
) -> dict:
    data: dict[str, object] = {"fire_at": fire_at.isoformat(), "type": job_type, "payload": payload}
    if event_id is not None:
        data["event_id"] = event_id
    res = await _execute(
        get_client().from_("scheduled_jobs").insert(data),
        "create_scheduled_job",
    )
    return res.data[0]


async def get_due_jobs(now: datetime) -> list[dict]:
    res = await _execute(
        get_client()
        .from_("scheduled_jobs")
        .select("*")
        .eq("done", False)
        .lte("fire_at", now.isoformat())
        .order("fire_at"),
        "get_due_jobs",
    )
    return res.data


async def mark_job_done(job_id: int) -> None:
    await _execute(
        get_client().from_("scheduled_jobs").update({"done": True}).eq("id", job_id),
        "mark_job_done",
    )


async def mark_job_failed(job_id: int, attempts: int, error: str) -> None:
    """يسجّل فشل تنفيذ مهمة (attempts + last_error) بدل ترك الفشل صامتاً.
    المهمة تبقى done=False فتُعاد المحاولة بالدورة القادمة لـ process_due_jobs."""
    await _execute(
        get_client().from_("scheduled_jobs").update({
            "attempts": attempts, "last_error": error[:2000],
        }).eq("id", job_id),
        "mark_job_failed",
    )


async def delete_scheduled_jobs_for_event(event_id: int) -> None:
    """يمسح تذكيرات حدث تقويم معيّن (تُستدعى قبل إعادة إنشائها عند التعديل، أو عند الحذف)."""
    await _execute(
        get_client()
        .from_("scheduled_jobs")
        .delete()
        .eq("type", "reminder")
        .eq("done", False)
        .eq("event_id", event_id),
        "delete_scheduled_jobs_for_event",
    )


async def cancel_pending_jobs(job_type: str, lesson_id: int) -> None:
    """يمسح المهام المعلّقة (nudge/quiz) لدرس معيّن — تُستخدم عند تفاعل المستخدم."""
    await _execute(
        get_client()
        .from_("scheduled_jobs")
        .delete()
        .eq("type", job_type)
        .eq("done", False)
        .filter("payload->>lesson_id", "eq", str(lesson_id)),
        "cancel_pending_jobs",
    )


async def any_nudge_fired(lesson_id: int) -> bool:
    """هل سبق وأُرسل نداء تصعيد واحد على الأقل لهذا الدرس؟ (تستخدمها analytics)."""
    res = await _execute(
        get_client()
        .from_("scheduled_jobs")
        .select("id")
        .eq("type", "nudge")
        .eq("done", True)
        .filter("payload->>lesson_id", "eq", str(lesson_id))
        .limit(1),
        "any_nudge_fired",
    )
    return len(res.data) > 0


# ---------- submissions ----------

async def create_submission(
    lesson_id: int,
    file_type: str,
    telegram_file_id: str | None,
    extracted_text: str | None,
    is_verified: bool | None,
    feedback: str | None,
) -> dict:
    res = await _execute(
        get_client().from_("submissions").insert({
            "lesson_id": lesson_id,
            "file_type": file_type,
            "telegram_file_id": telegram_file_id,
            "extracted_text": extracted_text,
            "is_verified": is_verified,
            "feedback": feedback,
        }),
        "create_submission",
    )
    return res.data[0]


# ---------- courses (يستخدمها agent.py لتبديل الكورس) ----------

async def list_courses() -> list[dict]:
    res = await _execute(
        get_client().from_("courses").select("*").order("name"),
        "list_courses",
    )
    return res.data


async def find_courses_by_name(name: str) -> list[dict]:
    res = await _execute(
        get_client().from_("courses").select("*").ilike("name", f"%{name}%"),
        "find_courses_by_name",
    )
    return res.data


# ---------- استيعاب الملفات كمصدر كورس (core/ingest.py) ----------

async def update_course(course_id: int, fields: dict) -> None:
    await _execute(
        get_client().from_("courses").update(fields).eq("id", course_id),
        "update_course",
    )


async def create_course(name: str) -> dict:
    """ينشئ كورساً جديداً (بدون upsert — يفشل لو الاسم مكرر، والمستدعي يعالج DbError)."""
    res = await _execute(
        get_client().from_("courses").insert({"name": name, "active": True}),
        "create_course",
    )
    return res.data[0]


async def create_source(
    course_id: int,
    file_type: str,
    telegram_file_id: str | None,
    title: str | None,
    extracted_text: str | None,
) -> dict:
    res = await _execute(
        get_client().from_("sources").insert({
            "course_id": course_id,
            "file_type": file_type,
            "telegram_file_id": telegram_file_id,
            "title": title,
            "extracted_text": extracted_text,
        }),
        "create_source",
    )
    return res.data[0]


# ---------- استيراد الكورسات (يستخدمها scripts/import_course.py) ----------

async def upsert_course(name: str) -> dict:
    res = await _execute(
        get_client().from_("courses").upsert({"name": name, "active": True}, on_conflict="name"),
        "upsert_course",
    )
    return res.data[0]


async def upsert_lessons(rows: list[dict]) -> None:
    await _execute(
        get_client().from_("lessons").upsert(rows, on_conflict="course_id,lesson_no"),
        "upsert_lessons",
    )


async def init_progress(lesson_ids: list[int]) -> None:
    """إنشاء صفوف progress بحالة pending، مع تجاهل الدروس الموجودة مسبقاً."""
    payload = [{"lesson_id": lid, "status": "pending"} for lid in lesson_ids]
    await _execute(
        get_client()
        .from_("progress")
        .upsert(payload, on_conflict="lesson_id", ignore_duplicates=True),
        "init_progress",
    )


# ---------- analytics_log (المرحلة 3) ----------

async def upsert_analytics_log(day: date, fields: dict) -> None:
    payload = {"date": day.isoformat(), **fields}
    await _execute(
        get_client().from_("analytics_log").upsert(payload, on_conflict="date"),
        "upsert_analytics_log",
    )


async def get_analytics_log(since: date | None = None) -> list[dict]:
    query = get_client().from_("analytics_log").select("*").order("date")
    if since is not None:
        query = query.gte("date", since.isoformat())
    res = await _execute(query, "get_analytics_log")
    return res.data


# ---------- تقويم Google (المرحلة 5 — core/calendar.py) ----------

async def list_calendar_events(since: datetime, until: datetime, include_deleted: bool = False) -> list[dict]:
    query = (
        get_client()
        .from_("calendar_events")
        .select("*")
        .gte("start_at", since.isoformat())
        .lte("start_at", until.isoformat())
        .order("start_at")
    )
    if not include_deleted:
        query = query.is_("deleted_at", "null")
    res = await _execute(query, "list_calendar_events")
    return res.data


async def find_calendar_event_by_lesson(lesson_id: int) -> dict | None:
    """يبحث عن حدث مرتبط بدرس معيّن (linked_type='lesson') — تستخدمها core/mentor.py
    لتفادي جدولة مراجعة مكررة لنفس المفهوم الضعيف."""
    res = await _execute(
        get_client()
        .from_("calendar_events")
        .select("*")
        .eq("linked_type", "lesson")
        .eq("linked_id", lesson_id)
        .is_("deleted_at", "null")
        .limit(1),
        "find_calendar_event_by_lesson",
    )
    return res.data[0] if res.data else None


async def get_calendar_event(event_id: int) -> dict | None:
    res = await _execute(
        get_client().from_("calendar_events").select("*").eq("id", event_id).maybe_single(),
        "get_calendar_event",
    )
    return res.data


async def find_calendar_events(
    title_query: str, day: date | None = None, include_deleted: bool = False,
) -> list[dict]:
    """بحث تقريبي بالعنوان (ilike) مع تضييق اختياري ليوم معيّن — يغذّي تدفق
    تحديد الحدث المقصود عند تعديل/حذف بالكلام الحر (core/agent.py)."""
    query = get_client().from_("calendar_events").select("*").ilike("title", f"%{title_query}%")
    if day is not None:
        day_start = datetime.combine(day, datetime.min.time(), tzinfo=settings.tz)
        query = query.gte("start_at", day_start.isoformat())
        query = query.lt("start_at", (day_start + timedelta(days=1)).isoformat())
    if not include_deleted:
        query = query.is_("deleted_at", "null")
    res = await _execute(query.order("start_at"), "find_calendar_events")
    return res.data


async def list_nearest_calendar_events(now: datetime, limit: int = 3) -> list[dict]:
    """أقرب الأحداث القادمة زمنياً — تُستخدم لاقتراح بدائل لو ما لقينا تطابقاً بالبحث."""
    res = await _execute(
        get_client()
        .from_("calendar_events")
        .select("*")
        .gte("start_at", now.isoformat())
        .is_("deleted_at", "null")
        .order("start_at")
        .limit(limit),
        "list_nearest_calendar_events",
    )
    return res.data


async def create_calendar_event_row(
    title: str,
    start_at: datetime,
    end_at: datetime,
    linked_type: str,
    linked_id: int | None = None,
    description: str | None = None,
    location: str | None = None,
    reminder_minutes: list[int] | None = None,
    recurrence: str | None = None,
) -> dict:
    """ينشئ صف الحدث بحالة sync_status='pending' قبل استدعاء Google — عشان لو فشل
    الاستدعاء يبقى صف يسجّل الفشل بدل ما يختفي بصمت (core/calendar.py يحدّثه بعدها)."""
    res = await _execute(
        get_client().from_("calendar_events").insert({
            "google_event_id": None,
            "title": title,
            "description": description,
            "location": location,
            "start_at": start_at.isoformat(),
            "end_at": end_at.isoformat(),
            "linked_type": linked_type,
            "linked_id": linked_id,
            "reminder_minutes": reminder_minutes or [],
            "recurrence": recurrence,
            "sync_status": "pending",
        }),
        "create_calendar_event_row",
    )
    return res.data[0]


async def update_calendar_event_row(event_id: int, fields: dict) -> dict:
    fields = {**fields, "updated_at": datetime.now(settings.tz).isoformat()}
    res = await _execute(
        get_client().from_("calendar_events").update(fields).eq("id", event_id),
        "update_calendar_event_row",
    )
    return res.data[0]


async def soft_delete_calendar_event_row(event_id: int) -> None:
    await _execute(
        get_client()
        .from_("calendar_events")
        .update({
            "deleted_at": datetime.now(settings.tz).isoformat(),
            "sync_status": "synced", "sync_error": None,
        })
        .eq("id", event_id),
        "soft_delete_calendar_event_row",
    )


async def restore_calendar_event_row(event_id: int) -> None:
    await _execute(
        get_client().from_("calendar_events").update({"deleted_at": None}).eq("id", event_id),
        "restore_calendar_event_row",
    )


# ---------- الأهداف (المرحلة 5 — core/goals.py) ----------

async def create_goal(
    title: str,
    goal_type: str,
    period_start: date,
    period_end: date,
    parent_goal_id: int | None = None,
    target_metric: float | None = None,
) -> dict:
    res = await _execute(
        get_client().from_("goals").insert({
            "title": title,
            "type": goal_type,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "parent_goal_id": parent_goal_id,
            "target_metric": target_metric,
        }),
        "create_goal",
    )
    return res.data[0]


async def get_goal(goal_id: int) -> dict | None:
    res = await _execute(
        get_client().from_("goals").select("*").eq("id", goal_id).maybe_single(),
        "get_goal",
    )
    return res.data


async def list_goals(status: str | None = "active") -> list[dict]:
    query = get_client().from_("goals").select("*").order("period_start")
    if status is not None:
        query = query.eq("status", status)
    res = await _execute(query, "list_goals")
    return res.data


async def update_goal(goal_id: int, fields: dict) -> None:
    await _execute(
        get_client().from_("goals").update(fields).eq("id", goal_id),
        "update_goal",
    )


async def create_goal_link(goal_id: int, linked_type: str, linked_id: int) -> dict:
    res = await _execute(
        get_client().from_("goal_links").insert({
            "goal_id": goal_id, "linked_type": linked_type, "linked_id": linked_id,
        }),
        "create_goal_link",
    )
    return res.data[0]


async def get_goal_links(goal_id: int) -> list[dict]:
    res = await _execute(
        get_client().from_("goal_links").select("*").eq("goal_id", goal_id),
        "get_goal_links",
    )
    return res.data


async def create_checkin(goal_id: int, day: date, progress_delta: float, note: str | None = None) -> dict:
    res = await _execute(
        get_client().from_("checkins").insert({
            "goal_id": goal_id, "date": day.isoformat(), "progress_delta": progress_delta, "note": note,
        }),
        "create_checkin",
    )
    return res.data[0]

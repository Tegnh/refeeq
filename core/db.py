"""طبقة الوصول لقاعدة البيانات: Supabase عبر PostgREST.

كل استدعاء خارجي يمر عبر _execute التي تسجّل الخطأ وترفع DbError موحّد.
"""

import logging
from datetime import date, datetime, timedelta

from postgrest import AsyncPostgrestClient
from postgrest.exceptions import APIError

from core import matching
from core.settings import settings

logger = logging.getLogger(__name__)

_client: AsyncPostgrestClient | None = None

# يُملأ مرة عند الإقلاع من check_schema() — أي جدول/عمود ناقص يُسجَّل هنا، عشان
# رسالة الخطأ للمستخدم تقول السبب الحقيقي بدل "خطأ تقني" غامض (bot/handlers.py).
schema_problems: list[str] = []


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


# ---------- فحص السكيما عند الإقلاع ----------
# كل جدول مع الأعمدة اللي يعتمد عليها الكود فعلاً. الفحص يستعلم عنها صراحة، فأي
# عمود ناقص يظهر كخطأ 42703 بدل ما ينفجر لاحقاً وسط محادثة المستخدم.

REQUIRED_SCHEMA: dict[str, tuple[str, ...]] = {
    "settings": (
        "id", "reminder_time", "study_minutes", "paused_until",
        "active_course_id", "tomorrow_override_time", "google_refresh_token",
    ),
    "streaks": ("id", "current_streak", "longest_streak", "last_active_date"),
    "courses": ("id", "name", "active"),
    "lessons": ("id", "course_id", "lesson_no", "title", "url", "minutes", "concept", "check_question", "answer_key"),
    "progress": (
        "lesson_id", "status", "sent_at", "started_at", "completed_at",
        "skipped_at", "answer_text", "is_correct", "skip_reason",
    ),
    "scheduled_jobs": ("id", "fire_at", "type", "payload", "done", "attempts", "last_error", "event_id"),
    "submissions": ("id", "lesson_id", "file_type", "telegram_file_id", "extracted_text", "is_verified", "feedback"),
    "analytics_log": ("id", "date", "started_without_nudge", "response_minutes", "skip_reason", "is_survival_day"),
    "sources": ("id", "course_id", "file_type", "telegram_file_id", "title", "extracted_text"),
    "calendar_events": (
        "id", "google_event_id", "title", "start_at", "end_at", "linked_type", "linked_id",
        "description", "location", "reminder_minutes", "recurrence", "deleted_at",
        "sync_status", "sync_error", "updated_at",
    ),
    "goals": ("id", "title", "type", "period_start", "period_end", "status", "parent_goal_id", "target_metric", "current_value"),
    "goal_links": ("id", "goal_id", "linked_type", "linked_id"),
    "checkins": ("id", "goal_id", "date", "note", "progress_delta"),
    "bot_lock": ("id", "instance_id", "hostname", "acquired_at", "heartbeat_at"),
    "pending_plans": ("chat_id", "course_name", "lessons", "file_type", "telegram_file_id", "title", "extracted_text", "awaiting_edit"),
    "conversation_turns": ("id", "chat_id", "role", "content", "created_at"),
}


async def check_schema() -> list[str]:
    """يفحص وجود كل جدول/عمود يحتاجه الكود. يرجع قائمة المشاكل (فاضية = سليم).

    تُستدعى مرة عند الإقلاع (bot/main.py) وعند /health. النتيجة تُخزَّن في
    schema_problems عشان معالج الأخطاء يفرّق بين "قاعدة بيانات ناقصة" و"خطأ عابر".
    """
    problems: list[str] = []
    for table, columns in REQUIRED_SCHEMA.items():
        try:
            await get_client().from_(table).select(",".join(columns)).limit(1).execute()
        except APIError as exc:
            message = exc.message or str(exc)
            problems.append(f"{table}: {message}")
        except Exception as exc:  # مشكلة اتصال — نوقف الفحص، مو خطأ سكيما
            logger.error("تعذّر فحص السكيما (مشكلة اتصال): %s", exc)
            return [f"connection: {exc}"]

    schema_problems.clear()
    schema_problems.extend(problems)
    if problems:
        logger.error("سكيما قاعدة البيانات ناقصة (%d مشكلة): %s", len(problems), " | ".join(problems))
    else:
        logger.info("فحص السكيما: كل الجداول والأعمدة المطلوبة موجودة")
    return problems


# ---------- قفل النسخة الواحدة (core/lock.py) ----------

async def get_bot_lock() -> dict | None:
    res = await _execute(
        get_client().from_("bot_lock").select("*").eq("id", 1).maybe_single(),
        "get_bot_lock",
    )
    return res.data if res else None


async def create_bot_lock_row(instance_id: str, hostname: str, now: datetime) -> None:
    """ينشئ صف القفل (id=1) ويأخذه — للحالة النادرة اللي فيها الجدول موجود بلا صف."""
    await _execute(
        get_client().from_("bot_lock").upsert({
            "id": 1,
            "instance_id": instance_id,
            "hostname": hostname,
            "acquired_at": now.isoformat(),
            "heartbeat_at": now.isoformat(),
        }, on_conflict="id"),
        "create_bot_lock_row",
    )


async def take_bot_lock(
    instance_id: str, hostname: str, previous_instance_id: str | None, now: datetime,
) -> bool:
    """يحاول أخذ القفل بشرط أن يكون حامله لسا هو previous_instance_id (أو فاضياً).

    الشرط جزء من جملة UPDATE واحدة، فلو حاولت نسختان بنفس اللحظة وحدة بس تنجح.
    """
    query = get_client().from_("bot_lock").update({
        "instance_id": instance_id,
        "hostname": hostname,
        "acquired_at": now.isoformat(),
        "heartbeat_at": now.isoformat(),
    }).eq("id", 1)
    query = (
        query.is_("instance_id", "null") if previous_instance_id is None
        else query.eq("instance_id", previous_instance_id)
    )
    res = await _execute(query, "take_bot_lock")
    return bool(res.data)


async def heartbeat_bot_lock(instance_id: str, now: datetime) -> bool:
    """يجدّد نبضة القفل. False معناها نسخة ثانية سحبت القفل — النسخة الحالية لازم تتوقف."""
    res = await _execute(
        get_client().from_("bot_lock")
        .update({"heartbeat_at": now.isoformat()})
        .eq("id", 1)
        .eq("instance_id", instance_id),
        "heartbeat_bot_lock",
    )
    return bool(res.data)


async def release_bot_lock(instance_id: str) -> None:
    """يحرّر القفل عند الإغلاق النظيف عشان النسخة الجاية تبدأ فوراً بلا انتظار المهلة."""
    await _execute(
        get_client().from_("bot_lock")
        .update({"instance_id": None, "hostname": None, "heartbeat_at": None})
        .eq("id", 1)
        .eq("instance_id", instance_id),
        "release_bot_lock",
    )


# ---------- خطط الكورسات المعلّقة (core/ingest.py) ----------

async def save_pending_plan(chat_id: int, plan: dict) -> None:
    payload = {
        "chat_id": chat_id,
        "course_name": plan["course_name"],
        "lessons": plan["lessons"],
        "file_type": plan.get("file_type"),
        "telegram_file_id": plan.get("telegram_file_id"),
        "title": plan.get("title"),
        "extracted_text": plan.get("extracted_text"),
        "awaiting_edit": plan.get("awaiting_edit", False),
        "updated_at": datetime.now(settings.tz).isoformat(),
    }
    await _execute(
        get_client().from_("pending_plans").upsert(payload, on_conflict="chat_id"),
        "save_pending_plan",
    )


async def get_pending_plan(chat_id: int) -> dict | None:
    res = await _execute(
        get_client().from_("pending_plans").select("*").eq("chat_id", chat_id).maybe_single(),
        "get_pending_plan",
    )
    return res.data if res else None


async def delete_pending_plan(chat_id: int) -> None:
    await _execute(
        get_client().from_("pending_plans").delete().eq("chat_id", chat_id),
        "delete_pending_plan",
    )


# ---------- تاريخ المحادثة (core/agent.py) ----------
# كل دور (رسالة مستخدم أو رد بوت) يُحفظ هنا عشان تصنيف النية يشوف سياق المحادثة
# بدل ما يصنّف كل رسالة بمعزل — السبب الحقيقي لأخطاء مثل: المستخدم يغيّر الكورس
# النشط وبالرسالة اللي بعدها البوت يسأله "أي كورس تبي تبدأ فيه؟".

CONVERSATION_CONTENT_LIMIT = 2000


async def save_conversation_turn(chat_id: int, role: str, content: str) -> None:
    await _execute(
        get_client().from_("conversation_turns").insert({
            "chat_id": chat_id,
            "role": role,
            "content": (content or "")[:CONVERSATION_CONTENT_LIMIT],
        }),
        "save_conversation_turn",
    )


async def get_recent_turns(chat_id: int, limit: int = 10) -> list[dict]:
    """آخر `limit` دور بترتيب زمني تصاعدي (الأقدم أولاً) — جاهز للتمرير كسياق."""
    res = await _execute(
        get_client()
        .from_("conversation_turns")
        .select("role, content, created_at")
        .eq("chat_id", chat_id)
        .order("id", desc=True)
        .limit(limit),
        "get_recent_turns",
    )
    return list(reversed(res.data or []))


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


def lesson_progress(lesson: dict) -> dict | None:
    """صف progress المضمّن داخل صف lessons — أو None لو ما فيه.

    لازم يمر كل وصول للـ progress المضمّن من هنا: PostgREST يقرر شكل الرد حسب
    نوع العلاقة، ولأن progress.lesson_id فريد (unique) يعتبرها علاقة واحد-لواحد
    ويرجّع **كائناً** لا قائمة. الكود كان يفترض قائمة دايماً (prog[0]) فينفجر
    بـ KeyError: 0 على بيانات حقيقية. نطبّع الشكلين هنا عشان ما يعتمد البوت على
    تفصيلة داخلية بمحرّك PostgREST.
    """
    prog = lesson.get("progress")
    if isinstance(prog, list):
        return prog[0] if prog else None
    return prog or None


def lesson_status(lesson: dict) -> str:
    prog = lesson_progress(lesson)
    return prog["status"] if prog else "pending"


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
    return max(started, key=lambda lesson: (lesson_progress(lesson) or {}).get("started_at") or "")


async def get_awaiting_quiz_lesson(course_id: int, now: datetime) -> dict | None:
    """درس status=started، سؤاله جاء وقته (started_at + minutes + 5) وما جاوب عليه بعد."""
    for lesson in await get_lessons_with_progress(course_id):
        if lesson_status(lesson) != "started":
            continue
        prog = lesson_progress(lesson) or {}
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
    """يبحث عن كورس بالاسم اللي ذكره المستخدم بكلامه الحر.

    المطابقة تصير ببايثون (core/matching.py) لا بـ ilike على السيرفر: البحث الحرفي
    كان يفشل على اختلاف بسيط بترتيب الكلمات أو كلمة الوصل ("Git and GitHub" مقابل
    الكورس المخزّن "GitHub و Git")، وعدد الكورسات هنا صغير فجلبها كلها أرخص من
    خسارة التطابق.
    """
    return matching.match_courses(name, await list_courses())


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


async def create_course_unique(name: str) -> dict:
    """مثل create_course لكن يتفادى تصادم الاسم المكرر بإضافة رقم ("الاسم (2)").

    اسم الكورس يجي من LLM، فتكراره وارد جداً لما يرفع المستخدم ملفاً عن نفس
    الموضوع مرتين — ما يستاهل يوقف إنشاء الكورس كله برسالة خطأ.
    """
    taken = {course["name"] for course in await list_courses()}
    candidate = name
    suffix = 2
    while candidate in taken:
        candidate = f"{name} ({suffix})"
        suffix += 1
    return await create_course(candidate)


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

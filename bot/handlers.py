"""أوامر البوت وأزراره. يرد فقط على MY_CHAT_ID ويتجاهل أي شخص آخر."""

import io
import logging
from datetime import datetime, timedelta

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, ErrorEvent, Message
from pypdf import PdfReader

from bot import keyboards, texts
from core import agent, analytics, db, goals, ingest, llm, lock, nudge, progress, reports
from core import calendar as gcal
from core.settings import settings

logger = logging.getLogger(__name__)

router = Router()
router.message.filter(F.from_user.id == settings.my_chat_id)
router.callback_query.filter(F.from_user.id == settings.my_chat_id)

# chat_id بانتظار توكن /link_calendar برسالة منفصلة (bot/handlers.py:cmd_link_calendar
# و on_free_text) — حالة محادثة قصيرة العمر (رسالة واحدة تالية بس)، بلا حاجة لتخزين دائم.
_awaiting_calendar_token: set[int] = set()


def _now() -> datetime:
    return datetime.now(settings.tz)


def _fmt_time(value: str | None) -> str:
    return (value or "07:00")[:5]


async def send_today_lesson(bot: Bot, chat_id: int) -> None:
    """إرسال أول درس pending في الكورس النشط. تستخدمها /today والجدولة اليومية.

    درس واحد كحد أقصى في اليوم: لو فيه تفاعل مسجّل اليوم (بدأ/خلص/تخطّى)
    ما نرسل درساً ثانياً حتى لو المستخدم كرر /today.
    """
    settings_row = await db.get_settings_row()
    course_id = settings_row.get("active_course_id")
    if not course_id:
        await bot.send_message(chat_id, texts.NO_ACTIVE_COURSE)
        return

    today = _now().date()
    if await progress.already_engaged_today(course_id, today):
        await bot.send_message(chat_id, texts.ALREADY_ENGAGED_TODAY)
        return

    lesson = await db.get_next_pending_lesson(course_id)
    if lesson is None:
        await bot.send_message(chat_id, texts.COURSE_FINISHED)
        return

    streak_row = await db.get_streak_row()
    # كورسات الملفات (core/ingest.py) بلا روابط — نعرض فكرة الدرس بدل سطر رابط فاضي.
    if lesson.get("url"):
        extra = texts.LESSON_LINK_LINE.format(url=lesson["url"])
    elif lesson.get("concept"):
        extra = texts.LESSON_CONCEPT_LINE.format(concept=lesson["concept"])
    else:
        extra = ""

    text = texts.DAILY_LESSON.format(
        lesson_no=lesson["lesson_no"],
        title=lesson["title"],
        minutes=lesson["minutes"],
        extra=extra,
        streak=db.effective_streak(streak_row, today),
    )
    await bot.send_message(chat_id, text, reply_markup=keyboards.lesson_kb(lesson["id"]))
    await db.set_progress(lesson["id"], {"sent_at": _now().isoformat()})
    await nudge.schedule_nudges(lesson["id"])


async def send_quiz_question(bot: Bot, lesson_id: int) -> None:
    """يرسل سؤال التحقق. تستدعيها المهمة المجدولة بعد started_at + minutes + 5."""
    lesson = await db.get_lesson(lesson_id)
    if lesson is None or not lesson.get("check_question"):
        return
    await bot.send_message(settings.my_chat_id, texts.QUIZ_QUESTION.format(question=lesson["check_question"]))


async def _handle_quiz_answer(message: Message, lesson: dict) -> None:
    try:
        result = await llm.grade(lesson["check_question"], lesson["answer_key"], message.text)
        is_correct = bool(result.get("is_correct"))
        feedback = result.get("feedback") or texts.GENERIC_ERROR
        await db.set_progress(lesson["id"], {
            "answer_text": message.text,
            "is_correct": is_correct,
            "status": "done",
            "completed_at": _now().isoformat(),
        })
        await message.answer(feedback)
    except llm.LlmError:
        logger.exception("فشل تصحيح إجابة الدرس id=%s بكل مزودي LLM", lesson["id"])
        await db.set_progress(lesson["id"], {
            "answer_text": message.text,
            "is_correct": None,
            "status": "done",
            "completed_at": _now().isoformat(),
        })
        await message.answer(texts.QUIZ_GRADE_UNAVAILABLE)
    await db.register_activity(_now().date())


async def _extract_document_text(message: Message) -> tuple[str, str] | None:
    """يرجع (نوع_الملف, النص المستخرج) أو None لو النوع غير مدعوم."""
    doc = message.document
    file = await message.bot.get_file(doc.file_id)
    buf = io.BytesIO()
    await message.bot.download_file(file.file_path, destination=buf)
    buf.seek(0)

    name = (doc.file_name or "").lower()
    if doc.mime_type == "application/pdf" or name.endswith(".pdf"):
        reader = PdfReader(buf)
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        return "pdf", text.strip()
    if doc.mime_type == "text/plain" or name.endswith(".txt"):
        return "txt", buf.read().decode("utf-8", errors="replace").strip()
    return None


async def _find_submission_lesson() -> dict | None:
    """الدرس status=started الحالي، إن وجد — يحدّد هل الملف الوارد تسليم أو مصدر كورس جديد."""
    settings_row = await db.get_settings_row()
    course_id = settings_row.get("active_course_id")
    return await db.get_current_started_lesson(course_id) if course_id else None


async def _handle_submission(message: Message, lesson: dict, is_photo: bool) -> None:
    if not is_photo:
        extracted = await _extract_document_text(message)
        if extracted is None:
            await message.answer(texts.SUBMISSION_UNSUPPORTED)
            return
        file_type, text = extracted

    await message.answer(texts.SUBMISSION_RECEIVED)

    try:
        if is_photo:
            file_id = message.photo[-1].file_id
            file = await message.bot.get_file(file_id)
            buf = io.BytesIO()
            await message.bot.download_file(file.file_path, destination=buf)
            result = await llm.verify_image(buf.getvalue(), "image/jpeg", lesson["title"], lesson["concept"])
            verified = bool(result.get("verified"))
            feedback = result.get("feedback") or texts.GENERIC_ERROR
        else:
            file_id = message.document.file_id
            result = await llm.grade(lesson["check_question"], lesson["answer_key"], text)
            verified = bool(result.get("is_correct"))
            feedback = result.get("feedback") or texts.GENERIC_ERROR
    except llm.LlmQuotaError:
        logger.warning("حصة LLM منتهية أثناء مراجعة تسليم لدرس id=%s", lesson["id"])
        await message.answer(texts.LLM_QUOTA_ERROR)
        return
    except llm.LlmError:
        logger.exception("فشل مراجعة التسليم لدرس id=%s", lesson["id"])
        await message.answer(texts.SUBMISSION_ERROR)
        return

    await db.create_submission(
        lesson_id=lesson["id"],
        file_type="photo" if is_photo else file_type,
        telegram_file_id=file_id,
        extracted_text=None if is_photo else text,
        is_verified=verified,
        feedback=feedback,
    )
    await message.answer(feedback)

    if verified:
        await db.set_progress(lesson["id"], {
            "status": "done",
            "is_correct": True,
            "completed_at": _now().isoformat(),
        })
        await db.cancel_pending_jobs("quiz", lesson["id"])
        await db.register_activity(_now().date())


# ---------- الأوامر ----------

@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    settings_row = await db.get_settings_row()
    await message.answer(texts.START.format(reminder_time=_fmt_time(settings_row.get("reminder_time"))))


@router.message(Command("today"))
async def cmd_today(message: Message) -> None:
    await send_today_lesson(message.bot, message.chat.id)


@router.message(Command("stats"))
async def cmd_stats(message: Message) -> None:
    await message.answer(await agent.build_stats_text())


@router.message(Command("insights"))
async def cmd_insights(message: Message) -> None:
    await message.answer(await analytics.build_insights_text())


@router.message(Command("pause"))
async def cmd_pause(message: Message, command: CommandObject) -> None:
    try:
        days = int((command.args or "").strip())
        if days < 1:
            raise ValueError
    except ValueError:
        await message.answer(texts.PAUSE_USAGE)
        return

    until = _now().date() + timedelta(days=days)
    await db.update_settings({"paused_until": until.isoformat()})
    await message.answer(texts.PAUSE_OK.format(date=until.isoformat()))


@router.message(Command("goals"))
async def cmd_goals(message: Message) -> None:
    await message.answer(await goals.build_goals_tree_text())


@router.message(Command("dashboard"))
async def cmd_dashboard(message: Message) -> None:
    await message.answer(await reports.build_dashboard_text())


@router.message(Command("health"))
async def cmd_health(message: Message) -> None:
    """فحص ذاتي: السكيما، مزودو LLM، ربط التقويم، الكورس النشط، وقفل النسخة الواحدة.

    وُجد بعد عطل حقيقي ضاع فيه وقت طويل: كل الأوامر كانت ترد "خطأ تقني" والسبب
    الحقيقي (جداول ناقصة بقاعدة البيانات) ما كان ظاهراً إلا باللوق.
    """
    lines = [texts.HEALTH_HEADER, ""]

    problems = await db.check_schema()
    if problems:
        detail = "\n".join(f"  - {problem}" for problem in problems[:12])
        lines.append(texts.HEALTH_DB_BROKEN.format(problems=detail))
    else:
        lines.append(texts.HEALTH_DB_OK)

    if not problems:
        settings_row = await db.get_settings_row()
        course_id = settings_row.get("active_course_id")
        if course_id:
            course = await db.get_course(course_id)
            lessons = await db.get_lessons_with_progress(course_id)
            done = sum(1 for lesson in lessons if db.lesson_status(lesson) == "done")
            lines.append(texts.HEALTH_COURSE.format(course=course["name"], done=done, total=len(lessons)))
        else:
            lines.append(texts.HEALTH_NO_COURSE)
        lines.append(
            texts.HEALTH_CALENDAR_LINKED if settings_row.get("google_refresh_token")
            else texts.HEALTH_CALENDAR_NOT_LINKED
        )

    providers = await llm.probe_providers()
    lines.append(texts.HEALTH_LLM.format(
        providers="\n".join(f"  - {name}: {state}" for name, state in providers.items()),
    ))

    instance = lock.current
    lines.append(texts.HEALTH_INSTANCE.format(
        instance=instance.instance_id if instance else "—",
        lock="فعّال ✅" if instance and instance.held else "معطّل ⚠️",
    ))

    await message.answer("\n\n".join(lines))


async def _do_link_calendar(message: Message, token: str) -> None:
    try:
        await gcal.link_account(token)
    except gcal.CalendarError:
        await message.answer(texts.LINK_CALENDAR_ERROR)
        return
    await message.answer(texts.LINK_CALENDAR_OK)


@router.message(Command("link_calendar"))
async def cmd_link_calendar(message: Message, command: CommandObject) -> None:
    """يربط/يعيد ربط تقويم Google من داخل البوت: التوكن يُنسخ من ناتج
    scripts/google_auth.py (يُشغَّل محلياً مرة) ويُحفظ بقاعدة البيانات مباشرة —
    بدون تعديل متغيرات بيئة أو إعادة نشر."""
    token = (command.args or "").strip()
    if not token:
        # وارد جداً يرسل المستخدم /link_calendar وحدها ثم يلصق التوكن برسالة
        # تالية (خصوصاً لو ضغط Enter بالغلط بعد كتابة الأمر). بدون هذي الحالة
        # كانت الرسالة التالية تروح لمعالج الكلام الحر ويرد "لم أفهم طلبك".
        _awaiting_calendar_token.add(message.chat.id)
        await message.answer(texts.LINK_CALENDAR_USAGE)
        return
    _awaiting_calendar_token.discard(message.chat.id)
    await _do_link_calendar(message, token)


# ---------- الأزرار ----------
# كل callback_data بصيغة "entity:action:id" (id لو موجود). كل معالج يستدعي
# callback.answer() أول شيء عشان يوقف مؤشر التحميل فوراً، ثم يعطّل أزرار
# الرسالة (edit_reply_markup) قبل أي معالجة عشان ما تنضغط مرتين.

@router.callback_query(F.data.startswith("lesson:start:"))
async def cb_lesson_started(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)

    lesson_id = int(callback.data.split(":")[2])
    lesson = await db.get_lesson(lesson_id)
    prog = await db.get_progress(lesson_id)
    started_at = _now()
    await db.set_progress(lesson_id, {"status": "started", "started_at": started_at.isoformat()})
    await db.register_activity(started_at.date())
    await nudge.cancel_nudges(lesson_id)
    await analytics.log_lesson_response(
        lesson_id, prog.get("sent_at") if prog else None, started_at, "started",
    )

    if lesson and lesson.get("check_question"):
        fire_at = started_at + timedelta(minutes=(lesson["minutes"] or 0) + 5)
        await db.create_scheduled_job(fire_at=fire_at, job_type="quiz", payload={"lesson_id": lesson_id})

    await callback.message.answer(texts.STARTED_OK)


@router.callback_query(F.data.startswith("lesson:skip:"))
async def cb_lesson_skip(callback: CallbackQuery) -> None:
    await callback.answer()
    lesson_id = int(callback.data.split(":")[2])
    await nudge.cancel_nudges(lesson_id)
    await callback.message.edit_reply_markup(reply_markup=keyboards.skip_reason_kb(lesson_id))
    await callback.message.answer(texts.SKIP_ASK_REASON)


@router.callback_query(F.data.startswith("lesson:skipreason:"))
async def cb_skip_reason(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)

    _, _, lesson_id_str, reason = callback.data.split(":")
    lesson_id = int(lesson_id_str)
    now = _now()
    prog = await db.get_progress(lesson_id)
    await db.set_progress(lesson_id, {"status": "skipped", "skip_reason": reason, "skipped_at": now.isoformat()})
    await analytics.log_lesson_response(
        lesson_id, prog.get("sent_at") if prog else None, now, "skipped", skip_reason=reason,
    )

    await callback.message.answer(texts.SKIP_REPLIES[reason])

    lesson = await db.get_lesson(lesson_id)
    course_id = lesson["course_id"] if lesson else None
    source = await progress.offer_survival_question(settings.my_chat_id, course_id, lesson_id) if course_id else None
    if source:
        await callback.message.answer(texts.SURVIVAL_OFFER.format(question=source["check_question"]))


@router.callback_query(F.data.startswith("nudge:defer:"))
async def cb_nudge_defer(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(texts.NUDGE_DEFER_OK)


@router.callback_query(F.data.startswith("agent:confirm:"))
async def cb_agent_confirm(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    confirmed = callback.data.split(":")[2] == "yes"
    await agent.handle_confirm(callback.bot, callback.message.chat.id, confirmed)


@router.callback_query(F.data.startswith("agent:pick:"))
async def cb_agent_pick(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    event_id = int(callback.data.split(":")[2])
    await agent.handle_pick(callback.bot, callback.message.chat.id, event_id)


@router.callback_query(F.data.startswith("agent:restore:"))
async def cb_agent_restore(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    event_id = int(callback.data.split(":")[2])
    await agent.handle_restore(callback.bot, callback.message.chat.id, event_id)


@router.callback_query(F.data == "agent:createinstead")
async def cb_agent_create_instead(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    await agent.handle_create_instead(callback.bot, callback.message.chat.id)


@router.callback_query(F.data == "course:approve")
async def cb_course_approve(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    chat_id = callback.message.chat.id

    try:
        result = await ingest.approve_plan(chat_id)
    except db.DbError:
        # الخطة رجعت معلّقة داخل ingest — نرجّع الأزرار كمان عشان يقدر يعيد
        # المحاولة فعلاً (كانت تُشال بأول ضغطة فيعلق المستخدم بلا مخرج).
        await callback.message.answer(texts.INGEST_APPROVE_ERROR, reply_markup=keyboards.course_plan_kb())
        return

    if result is None:
        await callback.message.answer(texts.INGEST_NO_PENDING)
        return

    await callback.message.answer(texts.INGEST_APPROVED.format(name=result["name"], count=result["count"]))
    await send_today_lesson(callback.bot, chat_id)


@router.callback_query(F.data == "course:edit")
async def cb_course_edit(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    chat_id = callback.message.chat.id

    if await ingest.request_edit(chat_id):
        await callback.message.answer(texts.INGEST_ASK_EDIT_NOTE)
    else:
        await callback.message.answer(texts.INGEST_NO_PENDING)


@router.callback_query(F.data == "course:cancel")
async def cb_course_cancel(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
    chat_id = callback.message.chat.id

    if await ingest.cancel_plan(chat_id):
        await callback.message.answer(texts.INGEST_CANCELLED)
    else:
        await callback.message.answer(texts.INGEST_NO_PENDING)


@router.callback_query(F.data.startswith("goal:checkin:"))
async def cb_goal_checkin(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)

    _, _, goal_id_str, delta_str = callback.data.split(":")
    goal_id = int(goal_id_str)
    delta = float(delta_str)

    if delta == 0:
        await callback.message.answer(texts.GOALS_CHECKIN_NONE_OK)
        return

    result = await goals.apply_checkin(goal_id, delta)
    pct_text = f"{result['pct']}%" if result["pct"] is not None else "—"
    await callback.message.answer(texts.GOALS_CHECKIN_DONE.format(pct=pct_text))


@router.callback_query(F.data.startswith("mentor:"))
async def cb_mentor_course(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)

    _, decision, course_id_str = callback.data.split(":")
    course_id = int(course_id_str)

    if decision == "continue":
        await callback.message.answer(texts.MENTOR_COURSE_CONTINUE)
        await send_today_lesson(callback.bot, callback.message.chat.id)
    elif decision == "reduce":
        await callback.message.answer(texts.MENTOR_COURSE_REDUCE)
    elif decision == "close":
        await db.update_course(course_id, {"active": False})
        settings_row = await db.get_settings_row()
        if settings_row.get("active_course_id") == course_id:
            await db.update_settings({"active_course_id": None})
        await callback.message.answer(texts.MENTOR_COURSE_CLOSED)


@router.callback_query()
async def cb_unknown(callback: CallbackQuery) -> None:
    """آخر معالج مسجّل: أي callback_data ما طابق نمطاً معروفاً أعلاه ينتهي هنا."""
    logger.warning("callback_data غير معروف من chat_id=%s: %r", callback.from_user.id, callback.data)
    await callback.answer(texts.CALLBACK_UNKNOWN, show_alert=True)


# ---------- الرسائل الحرة والملفات ----------

@router.message(F.photo)
async def on_photo(message: Message) -> None:
    lesson = await _find_submission_lesson()
    if lesson is not None:
        await _handle_submission(message, lesson, is_photo=True)
    else:
        await ingest.handle_file(message, is_photo=True)


@router.message(F.document)
async def on_document(message: Message) -> None:
    lesson = await _find_submission_lesson()
    if lesson is not None:
        await _handle_submission(message, lesson, is_photo=False)
    else:
        await ingest.handle_file(message, is_photo=False)


@router.message(F.text)
async def on_free_text(message: Message) -> None:
    if message.chat.id in _awaiting_calendar_token:
        _awaiting_calendar_token.discard(message.chat.id)
        await _do_link_calendar(message, (message.text or "").strip())
        return

    if progress.get_pending_survival(settings.my_chat_id) is not None:
        feedback = await progress.resolve_survival_answer(settings.my_chat_id, message.text)
        reply = f"{feedback}\n\n{texts.SURVIVAL_THANKS}" if feedback else texts.SURVIVAL_THANKS
        await message.answer(reply)
        return

    settings_row = await db.get_settings_row()
    course_id = settings_row.get("active_course_id")
    lesson = await db.get_awaiting_quiz_lesson(course_id, _now()) if course_id else None

    if lesson is not None:
        await _handle_quiz_answer(message, lesson)
        return

    if await ingest.is_awaiting_edit(message.chat.id):
        summary = await ingest.apply_edit(message.chat.id, message.text)
        markup = keyboards.course_plan_kb() if await ingest.has_pending_plan(message.chat.id) else None
        await message.answer(summary, reply_markup=markup)
        return

    await agent.handle_message(message.bot, message.chat.id, message.text)


# ---------- الأخطاء ----------

def _error_message(exc: Exception) -> str:
    """رسالة تشرح السبب الحقيقي بدل "خطأ تقني" لكل شيء.

    أهم حالة: DbError مع مشاكل سكيما معروفة من الإقلاع — يعني الحل إجراء إداري
    (تشغيل ملف الترقية) مو "جرّب مرة ثانية".
    """
    if isinstance(exc, llm.LlmQuotaError):
        return texts.LLM_QUOTA_ERROR
    if isinstance(exc, db.DbError):
        if db.schema_problems:
            problems = "\n".join(f"  - {problem}" for problem in db.schema_problems[:8])
            return texts.DB_SCHEMA_BROKEN.format(problems=problems)
        return texts.GENERIC_ERROR_WITH_DETAIL.format(detail=f"DB/{exc}")
    return texts.GENERIC_ERROR_WITH_DETAIL.format(detail=type(exc).__name__)


@router.errors()
async def on_error(event: ErrorEvent) -> None:
    logger.exception("خطأ غير معالج أثناء التعامل مع تحديث", exc_info=event.exception)
    text = _error_message(event.exception)
    try:
        update = event.update
        if update.message:
            await update.message.answer(text)
        elif update.callback_query:
            await update.callback_query.answer()
            if update.callback_query.message:
                await update.callback_query.message.answer(text)
    except Exception:
        logger.exception("فشل إبلاغ المستخدم بالخطأ")

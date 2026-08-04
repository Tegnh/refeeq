"""تصعيد التذكير: حتى 3 محاولات متدرجة اللهجة إذا ما تفاعل المستخدم مع درس اليوم.

الحالة تُقرأ من الجدول (scheduled_jobs) مباشرة، لا في الذاكرة —
يبقى صحيحاً حتى لو البوت أعاد التشغيل بين محاولة وأخرى.
"""

import logging
from datetime import datetime, timedelta

from aiogram import Bot

from bot import keyboards, texts
from core import db
from core.settings import settings

logger = logging.getLogger(__name__)

JOB_TYPE = "nudge"
_STAGE_DELAYS_MIN = {1: 30, 2: 120, 3: 240}  # 30 دقيقة، ساعتين، 4 ساعات


async def schedule_nudges(lesson_id: int) -> None:
    """تُستدعى فور إرسال درس اليوم: تجدول 3 نداءات تصعيد إن ما تفاعل المستخدم."""
    now = datetime.now(settings.tz)
    for stage, minutes in _STAGE_DELAYS_MIN.items():
        await db.create_scheduled_job(
            fire_at=now + timedelta(minutes=minutes),
            job_type=JOB_TYPE,
            payload={"lesson_id": lesson_id, "stage": stage},
        )
    logger.info("جدولة 3 نداءات تصعيد لدرس id=%s", lesson_id)


async def cancel_nudges(lesson_id: int) -> None:
    """تُستدعى عند [بدأت] أو [ما قدرت]: تمسح أي نداء تصعيد معلّق لنفس الدرس."""
    await db.cancel_pending_jobs(JOB_TYPE, lesson_id)


async def send_nudge(bot: Bot, job: dict) -> None:
    """تنفيذ نداء تصعيد مستحق. تتجاهله بصمت لو المستخدم تفاعل مع الدرس أصلاً."""
    payload = job["payload"]
    lesson_id = payload["lesson_id"]
    stage = payload["stage"]

    lesson = await db.get_lesson(lesson_id)
    if lesson is None:
        return

    lessons = await db.get_lessons_with_progress(lesson["course_id"])
    current = next((item for item in lessons if item["id"] == lesson_id), None)
    if current is None or db.lesson_status(current) != "pending":
        return  # تفاعل المستخدم (بدأ أو تخطى) — ما نزعجه

    if stage == 1:
        text = texts.NUDGE_STAGE_1.format(title=lesson["title"])
        markup = keyboards.lesson_kb(lesson_id)
    elif stage == 2:
        text = texts.NUDGE_STAGE_2.format(title=lesson["title"])
        markup = keyboards.lesson_kb(lesson_id)
    else:
        text = texts.NUDGE_STAGE_3
        markup = keyboards.nudge_defer_kb(lesson_id)

    await bot.send_message(settings.my_chat_id, text, reply_markup=markup)
    logger.info("أُرسل نداء تصعيد stage=%s لدرس id=%s", stage, lesson_id)

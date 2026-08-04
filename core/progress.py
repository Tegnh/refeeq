"""منطق الستريك المتقدم: قيد درس واحد باليوم + آلية "يوم النجاة".

يوم النجاة: إذا تخطّى المستخدم درس اليوم، نعرض عليه سؤال بديل من درس
مكتمل سابقاً (دقيقتين بس). لو جاوب — بغض النظر عن صحة الإجابة — الستريك
ما ينكسر. الهدف نفسي بحت: نمنع انهيار الدافع من صفر بسبب يوم صعب واحد.

حالة "السؤال البديل المعلّق" تُخزّن بالذاكرة (مثل core.agent._pending):
مبررة لأنها حالة محادثة قصيرة العمر (ثوانٍ لدقائق)، وفقدانها عند إعادة
تشغيل نادر الحدوث بلا ضرر حقيقي — نفس المنطق المستخدم في core/agent.py.
"""

import logging
import random
from datetime import date, datetime

from core import db
from core.settings import settings

logger = logging.getLogger(__name__)

# chat_id -> {"skipped_lesson_id", "source_lesson_id", "question", "answer_key"}
_pending_survival: dict[int, dict] = {}


def _parse_date(ts: str) -> date:
    return datetime.fromisoformat(ts).astimezone(settings.tz).date()


async def already_engaged_today(course_id: int, today: date) -> bool:
    """هل فيه درس بدأ أو خلص أو تخطّى اليوم؟ يمنع إرسال أكثر من درس باليوم."""
    for lesson in await db.get_lessons_with_progress(course_id):
        prog = (lesson.get("progress") or [None])[0]
        if not prog:
            continue
        for field in ("started_at", "completed_at", "skipped_at"):
            ts = prog.get(field)
            if ts and _parse_date(ts) == today:
                return True
    return False


async def offer_survival_question(chat_id: int, course_id: int, skipped_lesson_id: int) -> dict | None:
    """يختار سؤالاً من درس مكتمل سابقاً كبديل دقيقتين. يرجع None لو ما فيه درس مكتمل بعد."""
    lessons = await db.get_lessons_with_progress(course_id)
    candidates = [
        lesson for lesson in lessons
        if db.lesson_status(lesson) == "done"
        and lesson["id"] != skipped_lesson_id
        and lesson.get("check_question")
    ]
    if not candidates:
        return None

    source = random.choice(candidates)
    _pending_survival[chat_id] = {
        "skipped_lesson_id": skipped_lesson_id,
        "source_lesson_id": source["id"],
        "question": source["check_question"],
        "answer_key": source["answer_key"],
    }
    return source


def get_pending_survival(chat_id: int) -> dict | None:
    return _pending_survival.get(chat_id)


async def resolve_survival_answer(chat_id: int, answer_text: str) -> str:
    """يصحح الإجابة (للتغذية الراجعة فقط)، ويحافظ على الستريك بغض النظر عن صحتها."""
    from core import llm  # تجنّب استيراد دائري عند تحميل core.progress

    pending = _pending_survival.pop(chat_id)
    feedback = ""
    try:
        result = await llm.grade(pending["question"], pending["answer_key"], answer_text)
        feedback = (result.get("feedback") or "").strip()
    except llm.LlmError:
        logger.warning("فشل تصحيح إجابة يوم النجاة (بدون تأثير على الستريك)")

    today = datetime.now(settings.tz).date()
    await db.register_activity(today)
    await db.upsert_analytics_log(today, {"is_survival_day": True})
    logger.info("يوم نجاة: الستريك محفوظ (chat_id=%s)", chat_id)
    return feedback

"""تتبّع أنماط الاستخدام اليومية: هل بدأ بدون تصعيد، كم أخذ دقيقة يردّ، سبب التخطي.

يغذّي أمر /insights (نمط شامل) وتقرير الأسبوع في core/mapgen.py (آخر 7 أيام فقط).
"""

import logging
from collections import Counter
from datetime import date, datetime, timedelta

from core import db

logger = logging.getLogger(__name__)

AR_WEEKDAYS = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]


async def log_lesson_response(
    lesson_id: int,
    sent_at: str | None,
    responded_at: datetime,
    interaction: str,
    skip_reason: str | None = None,
) -> None:
    """تُستدعى عند أول تفاعل مع درس اليوم (بدأ أو تخطّى)."""
    response_minutes = None
    if sent_at:
        sent_dt = datetime.fromisoformat(sent_at)
        response_minutes = max(0, round((responded_at - sent_dt).total_seconds() / 60))

    fields = {"response_minutes": response_minutes}
    if interaction == "started":
        fields["started_without_nudge"] = not await db.any_nudge_fired(lesson_id)
    elif interaction == "skipped":
        fields["skip_reason"] = skip_reason

    await db.upsert_analytics_log(responded_at.date(), fields)


def _busiest_skip_weekday(rows: list[dict]) -> str | None:
    skip_rows = [r for r in rows if r.get("skip_reason")]
    if not skip_rows:
        return None
    counts = Counter(date.fromisoformat(r["date"]).weekday() for r in skip_rows)
    best_day, _ = counts.most_common(1)[0]
    return AR_WEEKDAYS[best_day]


async def build_insights_text() -> str:
    """/insights: أكثر يوم تخطّي، متوسط وقت الرد، نسبة الأيام اللي بدأ فيها بلا تنبيه."""
    from bot import texts

    rows = await db.get_analytics_log()
    if not rows:
        return texts.INSIGHTS_NO_DATA

    busiest_day = _busiest_skip_weekday(rows)

    response_values = [r["response_minutes"] for r in rows if r.get("response_minutes") is not None]
    avg_response = round(sum(response_values) / len(response_values)) if response_values else None

    nudge_values = [r["started_without_nudge"] for r in rows if r.get("started_without_nudge") is not None]
    no_nudge_pct = round(100 * sum(nudge_values) / len(nudge_values)) if nudge_values else None

    return texts.INSIGHTS.format(
        days_tracked=len(rows),
        busiest_day=busiest_day or "ما عندي بيانات تخطّي كافية",
        avg_response=avg_response if avg_response is not None else "—",
        no_nudge_pct=no_nudge_pct if no_nudge_pct is not None else "—",
    )


async def week_summary(course_id: int, today: date) -> dict:
    """أرقام آخر 7 أيام فعلية — يستخدمها core/mapgen.py لتوليد رسالة التقرير الأسبوعي."""
    since = today - timedelta(days=6)
    rows = await db.get_analytics_log(since=since)
    lessons = await db.get_lessons_with_progress(course_id)

    done_this_week = 0
    for lesson in lessons:
        if db.lesson_status(lesson) != "done":
            continue
        completed_at = (lesson.get("progress") or [{}])[0].get("completed_at")
        if completed_at and date.fromisoformat(completed_at[:10]) >= since:
            done_this_week += 1

    skipped_this_week = sum(1 for r in rows if r.get("skip_reason"))
    survival_days = sum(1 for r in rows if r.get("is_survival_day"))

    response_values = [r["response_minutes"] for r in rows if r.get("response_minutes") is not None]
    avg_response = round(sum(response_values) / len(response_values)) if response_values else None

    nudge_values = [r["started_without_nudge"] for r in rows if r.get("started_without_nudge") is not None]
    no_nudge_pct = round(100 * sum(nudge_values) / len(nudge_values)) if nudge_values else None

    return {
        "done": done_this_week,
        "skipped": skipped_this_week,
        "survival_days": survival_days,
        "avg_response_minutes": avg_response,
        "started_without_nudge_pct": no_nudge_pct,
    }

"""نظام الأهداف: سنوي ← ربعي ← شهري، مع ربط تلقائي بالكورس أو بالهدف الأب.

تقدّم الهدف يُحسب بطريقتين حسب نوعه (لا يُخزَّن مكرراً في مكانين):
- هدف مرتبط بكورس (goal_links.linked_type='course'): النسبة% تُحسب مباشرة من
  lessons/progress وقت العرض — نفس مصدر الحقيقة اللي يستخدمه /stats.
- هدف يدوي (بدون كورس، مثل حفظ جزء عمّ): current_value/target_metric يُحدَّثان
  عبر checkins (تحديث أسبوعي أو رسالة حرة).
"""

import calendar as _stdlib_calendar
import logging
from datetime import date, datetime

from core import db
from core.settings import settings

logger = logging.getLogger(__name__)

TYPE_LABEL = {"annual": "سنوي", "quarterly": "ربعي", "monthly": "شهري"}
_PARENT_TYPE = {"quarterly": "annual", "monthly": "quarterly"}
LAGGING_THRESHOLD_PCT = 20  # فرق (متوقع - فعلي) أكبر من هذا يُعتبر تأخّراً حقيقياً


def _annual_period(today: date) -> tuple[date, date]:
    return date(today.year, 1, 1), date(today.year, 12, 31)


def _quarterly_period(today: date) -> tuple[date, date]:
    quarter = (today.month - 1) // 3
    start_month = quarter * 3 + 1
    end_month = start_month + 2
    start = date(today.year, start_month, 1)
    end = date(today.year, end_month, _stdlib_calendar.monthrange(today.year, end_month)[1])
    return start, end


def _monthly_period(today: date) -> tuple[date, date]:
    start = date(today.year, today.month, 1)
    end = date(today.year, today.month, _stdlib_calendar.monthrange(today.year, today.month)[1])
    return start, end


_PERIOD_FN = {"annual": _annual_period, "quarterly": _quarterly_period, "monthly": _monthly_period}


def quarter_bounds(for_date: date) -> tuple[date, date]:
    """بداية ونهاية الربع اللي يقع فيه for_date — تستخدمها core/reports.py لمقارنة
    الربع الحالي بالسابق."""
    return _quarterly_period(for_date)


async def _find_parent_goal(goal_type: str, period_start: date, period_end: date) -> dict | None:
    """يبحث عن هدف نشط من النوع الأعلى مباشرة (شهري←ربعي، ربعي←سنوي) تتقاطع فترته."""
    parent_type = _PARENT_TYPE.get(goal_type)
    if parent_type is None:
        return None

    candidates = await db.list_goals(status="active")
    overlapping = [
        g for g in candidates
        if g["type"] == parent_type
        and date.fromisoformat(g["period_start"]) <= period_end
        and date.fromisoformat(g["period_end"]) >= period_start
    ]
    return overlapping[0] if overlapping else None


async def create_goal(
    title: str,
    goal_type: str,
    course_name: str | None = None,
    target_metric: float | None = None,
) -> dict:
    """ينشئ هدفاً، يربطه تلقائياً بالهدف الأب المتقاطع (لو فيه)، وبكورس لو الاسم
    طابق كورساً واحداً بالضبط. يرجع {"goal", "parent", "linked_course", "course_match_ambiguous"}.
    """
    today = datetime.now(settings.tz).date()
    period_start, period_end = _PERIOD_FN[goal_type](today)

    parent = await _find_parent_goal(goal_type, period_start, period_end)
    goal = await db.create_goal(
        title=title,
        goal_type=goal_type,
        period_start=period_start,
        period_end=period_end,
        parent_goal_id=parent["id"] if parent else None,
        target_metric=target_metric,
    )

    linked_course = None
    course_match_ambiguous = False
    if course_name:
        matches = await db.find_courses_by_name(course_name)
        if len(matches) == 1:
            linked_course = matches[0]
            await db.create_goal_link(goal["id"], "course", linked_course["id"])
        elif len(matches) > 1:
            course_match_ambiguous = True

    return {
        "goal": goal,
        "parent": parent,
        "linked_course": linked_course,
        "course_match_ambiguous": course_match_ambiguous,
    }


async def goal_progress_pct(goal: dict) -> float | None:
    """النسبة المئوية للتقدم، أو None لو ما فيه ما يكفي لحسابها (هدف يدوي بدون target_metric)."""
    links = await db.get_goal_links(goal["id"])
    course_link = next((link for link in links if link["linked_type"] == "course"), None)
    if course_link:
        lessons = await db.get_lessons_with_progress(course_link["linked_id"])
        if not lessons:
            return None
        done = sum(1 for lesson in lessons if db.lesson_status(lesson) == "done")
        return round(100 * done / len(lessons))

    target = goal.get("target_metric")
    if not target:
        return None
    pct = 100 * float(goal.get("current_value") or 0) / float(target)
    return round(min(pct, 100))


async def build_goals_tree_text() -> str:
    from bot import texts

    goals = await db.list_goals(status="active")
    if not goals:
        return texts.GOALS_EMPTY

    children: dict[int | None, list[dict]] = {}
    for goal in goals:
        children.setdefault(goal.get("parent_goal_id"), []).append(goal)

    lines: list[str] = []

    async def _render(goal: dict, depth: int) -> None:
        pct = await goal_progress_pct(goal)
        pct_text = f"{pct}%" if pct is not None else "—"
        indent = "  " * depth
        lines.append(f"{indent}- [{TYPE_LABEL[goal['type']]}] {goal['title']} ({pct_text})")
        for child in sorted(children.get(goal["id"], []), key=lambda g: g["period_start"]):
            await _render(child, depth + 1)

    roots = [goal for goal in goals if goal.get("parent_goal_id") is None]
    for root in sorted(roots, key=lambda g: (g["type"] != "annual", g["period_start"])):
        await _render(root, 0)

    return texts.GOALS_TREE_HEADER + "\n" + "\n".join(lines)


def expected_progress_pct(goal: dict) -> float:
    """النسبة المتوقعة لو التقدم كان خطياً حسب الوقت المنقضي من فترة الهدف.
    تُقارَن بـ goal_progress_pct الفعلي لاكتشاف الأهداف المتأخرة (core/mentor.py،
    core/reports.py — التقرير الربعي)."""
    start = date.fromisoformat(goal["period_start"])
    end = date.fromisoformat(goal["period_end"])
    today = datetime.now(settings.tz).date()
    total_days = (end - start).days or 1
    elapsed = max(0, min((today - start).days, total_days))
    return round(100 * elapsed / total_days)


async def goal_catchup_plan(goal: dict) -> dict | None:
    """خطة تعويض ملموسة: كم متبقي، كم يوم باقي، وكم يلزم بالأسبوع للّحاق.
    يرجع None لو الهدف بدون أي وحدة قياس (لا كورس مرتبط ولا target_metric)."""
    today = datetime.now(settings.tz).date()
    period_end = date.fromisoformat(goal["period_end"])
    days_left = max((period_end - today).days, 0)

    links = await db.get_goal_links(goal["id"])
    course_link = next((link for link in links if link["linked_type"] == "course"), None)
    if course_link:
        lessons = await db.get_lessons_with_progress(course_link["linked_id"])
        remaining = sum(1 for lesson in lessons if db.lesson_status(lesson) != "done")
        unit = "درس"
    elif goal.get("target_metric"):
        remaining_raw = max(float(goal["target_metric"]) - float(goal.get("current_value") or 0), 0)
        remaining = int(remaining_raw) if remaining_raw == int(remaining_raw) else round(remaining_raw, 1)
        unit = "وحدة"
    else:
        return None

    weeks_left = max(days_left / 7, 1 / 7)
    pace_per_week = round(remaining / weeks_left, 1) if remaining else 0
    return {"remaining": remaining, "days_left": days_left, "pace_per_week": pace_per_week, "unit": unit}


async def list_checkin_candidates() -> list[dict]:
    """الأهداف اللي تحتاج تحديث يدوي أسبوعي (target_metric محدد ولا مرتبطة بكورس)."""
    goals = await db.list_goals(status="active")
    return [goal for goal in goals if goal.get("target_metric")]


async def apply_checkin(goal_id: int, delta: float) -> dict:
    """يسجّل check-in ويحدّث current_value. يرجع {"goal", "pct"}."""
    today = datetime.now(settings.tz).date()
    await db.create_checkin(goal_id, today, delta)

    goal = await db.get_goal(goal_id)
    new_value = float(goal.get("current_value") or 0) + delta
    await db.update_goal(goal_id, {"current_value": new_value})
    goal["current_value"] = new_value

    pct = await goal_progress_pct(goal)
    return {"goal": goal, "pct": pct}

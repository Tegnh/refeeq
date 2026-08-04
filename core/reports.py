"""تقارير دورية (شهري/ربعي/سنوي) + لوحة /dashboard — كلها من بيانات حقيقية فقط.

قاعدة صارمة: كل رقم يظهر بالرسالة أو الـ PDF مُحسوب من قاعدة البيانات في هذا
الملف، ثم يُمرَّر جاهزاً لـ llm.chat() لصياغة الرسالة العربية فقط — الـ system
prompt يمنع النموذج صراحة من اختلاق أي رقم أو اسم غير موجود بالمعطيات.

قيد تصميمي: ملف الـ PDF (reportlab) والرسم البياني (Pillow) يستخدمان تسميات
إنجليزية/رقمية فقط — نفس القيد الموثّق في core/mapgen.py (خط Pillow/reportlab
الافتراضي ما يدعم تشكيل عربي صحيح). كل الأسماء والتفاصيل العربية الكاملة
(عنوان الكورس، عناوين الأهداف، المفاهيم) تروح في رسالة تليجرام النصية فقط،
والـ PDF ملحق رقمي/بياني مكمّل لها لا بديل عنها.
"""

import io
import logging
from collections import Counter
from datetime import date, datetime, timedelta

from aiogram import Bot
from aiogram.types import BufferedInputFile
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Image as RLImage
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from bot import texts
from core import calendar as gcal
from core import db, goals, llm
from core.analytics import AR_WEEKDAYS
from core.settings import settings

logger = logging.getLogger(__name__)


# ---------- أدوات مشتركة: استخراج الأرقام من البيانات ----------

def _lessons_completed_in_range(lessons: list[dict], start: date, end: date) -> list[dict]:
    result = []
    for lesson in lessons:
        prog = (lesson.get("progress") or [None])[0]
        if not prog or prog.get("status") != "done":
            continue
        completed_at = prog.get("completed_at")
        if not completed_at:
            continue
        completed_date = datetime.fromisoformat(completed_at).astimezone(settings.tz).date()
        if start <= completed_date <= end:
            result.append(lesson)
    return result


def _correct_rate(lessons: list[dict]) -> tuple[int, int]:
    """يرجع (عدد الصحيح, عدد الإجابات المصححة فعلياً — يستثني تسليمات بدون تصحيح)."""
    graded = [(lesson.get("progress") or [{}])[0].get("is_correct") for lesson in lessons]
    graded = [g for g in graded if g is not None]
    return sum(1 for g in graded if g), len(graded)


def _weak_concepts(lessons: list[dict]) -> list[str]:
    concepts = []
    for lesson in lessons:
        prog = (lesson.get("progress") or [{}])[0]
        if prog.get("is_correct") is False:
            concepts.append(lesson.get("concept") or lesson["title"])
    return concepts


def _busiest_weekday(rows: list[dict]) -> str | None:
    skip_rows = [r for r in rows if r.get("skip_reason")]
    if not skip_rows:
        return None
    counts = Counter(date.fromisoformat(r["date"]).weekday() for r in skip_rows)
    weekday, _ = counts.most_common(1)[0]
    return AR_WEEKDAYS[weekday]


async def _lessons_done_across_courses(start: date, end: date) -> int:
    total = 0
    for course in await db.list_courses():
        lessons = await db.get_lessons_with_progress(course["id"])
        total += len(_lessons_completed_in_range(lessons, start, end))
    return total


async def _courses_completed_in_range(start: date, end: date) -> list[str]:
    names = []
    for course in await db.list_courses():
        lessons = await db.get_lessons_with_progress(course["id"])
        if not lessons or any(db.lesson_status(lesson) != "done" for lesson in lessons):
            continue
        completed_dates = [
            datetime.fromisoformat(lesson["progress"][0]["completed_at"]).astimezone(settings.tz).date()
            for lesson in lessons
            if lesson.get("progress") and lesson["progress"][0].get("completed_at")
        ]
        if completed_dates and start <= max(completed_dates) <= end:
            names.append(course["name"])
    return names


# ---------- رسم ورسائل ----------

def _load_font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _bar_chart_png(labels: list[str], values: list[float]) -> bytes:
    if not values:
        values, labels = [0], ["-"]

    width = max(420, 90 * len(values) + 100)
    height = 300
    margin_left, margin_bottom, margin_top, margin_right = 60, 50, 30, 30
    chart_w = width - margin_left - margin_right
    chart_h = height - margin_bottom - margin_top
    max_val = max(values) or 1

    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = _load_font(14)

    gap = chart_w / len(values)
    bar_w = gap * 0.6
    for i, (label, value) in enumerate(zip(labels, values)):
        bar_h = (value / max_val) * chart_h if max_val else 0
        x0 = margin_left + i * gap + (gap - bar_w) / 2
        y1 = margin_top + chart_h
        y0 = y1 - bar_h
        draw.rectangle([x0, y0, x0 + bar_w, y1], fill=(66, 133, 244))
        draw.text((x0, y1 + 4), str(label), fill=(30, 30, 30), font=font)
        draw.text((x0, max(y0 - 18, 2)), str(round(value, 1)), fill=(30, 30, 30), font=font)

    draw.line([margin_left, margin_top, margin_left, margin_top + chart_h], fill=(0, 0, 0))
    draw.line([margin_left, margin_top + chart_h, margin_left + chart_w, margin_top + chart_h], fill=(0, 0, 0))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _build_pdf(
    title: str,
    generated_at: str,
    sections: list[tuple[str, list[tuple[str, str]]]],
    chart_png: bytes | None,
) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=1.5 * cm, bottomMargin=1.5 * cm)
    styles = getSampleStyleSheet()
    story = [
        Paragraph(title, styles["Title"]),
        Paragraph(f"Generated: {generated_at}", styles["Normal"]),
        Spacer(1, 0.5 * cm),
    ]

    if chart_png:
        story.append(RLImage(io.BytesIO(chart_png), width=15 * cm, height=7 * cm))
        story.append(Spacer(1, 0.5 * cm))

    for heading, rows in sections:
        story.append(Paragraph(heading, styles["Heading2"]))
        table = Table([[k, v] for k, v in rows], colWidths=[9 * cm, 6 * cm])
        table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ("FONTSIZE", (0, 0), (-1, -1), 10),
            ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story.append(table)
        story.append(Spacer(1, 0.4 * cm))

    doc.build(story)
    return buf.getvalue()


async def _generate_caption(system_prompt: str, numbers_text: str, fallback: str) -> str:
    try:
        result = await llm.chat(system_prompt, numbers_text)
        message = (result.get("message") or "").strip()
        return message or fallback
    except llm.LlmError:
        logger.warning("فشل توليد نص التقرير عبر LLM — استخدام نص افتراضي")
        return fallback


# ---------- التقرير الشهري ----------

MONTHLY_SYSTEM = (
    "أنت رفيق، بوت متابعة تعليمي. اكتب رسالة تقرير شهري قصيرة (4-5 أسطر) بالعربي، "
    "بنبرة صديق مباشر لا متحمّس. اعتمد فقط على الأرقام والأسماء المعطاة لك حرفياً — "
    "ممنوع تختلق أو تقدّر أي رقم أو اسم غير موجود بالمعطيات. غطِّ: الدروس المكتملة، "
    "نسبة الإجابات الصحيحة، أهم مفهوم ضعيف إن وجد، نشاط الجدولة بالتقويم، وتقدم "
    "الأهداف الشهرية إن وجدت.\n"
    'أرجع JSON فقط: {"message": "..."}'
)


async def build_monthly_report(bot: Bot) -> None:
    """يُستدعى آخر يوم بالشهر: يبني ملخصاً + PDF من بيانات الشهر الفعلية."""
    settings_row = await db.get_settings_row()
    course_id = settings_row.get("active_course_id")
    if not course_id:
        logger.info("لا يوجد كورس نشط — تخطي التقرير الشهري")
        return

    today = datetime.now(settings.tz).date()
    month_start = today.replace(day=1)

    course = await db.get_course(course_id)
    lessons = await db.get_lessons_with_progress(course_id)
    done_this_month = _lessons_completed_in_range(lessons, month_start, today)
    correct, graded_total = _correct_rate(done_this_month)
    weak = _weak_concepts(done_this_month)

    range_start = datetime.combine(month_start, datetime.min.time(), tzinfo=settings.tz)
    range_end = datetime.combine(today, datetime.max.time(), tzinfo=settings.tz)
    events = await db.list_calendar_events(range_start, range_end)
    session_events = [e for e in events if e.get("linked_type") == "session"]

    monthly_goals = [
        g for g in await db.list_goals(status="active")
        if g["type"] == "monthly" and date.fromisoformat(g["period_start"]).replace(day=1) == month_start
    ]
    goal_progress = [(g["title"], await goals.goal_progress_pct(g)) for g in monthly_goals]

    correct_line = (
        f"{round(100 * correct / graded_total)}% (من {graded_total} إجابة مصححة)"
        if graded_total else "غير متوفر (ما فيه إجابات مصححة هذا الشهر)"
    )
    goals_line = "؛ ".join(
        f"{title}: {pct}%" if pct is not None else f"{title}: غير متوفر"
        for title, pct in goal_progress
    ) or "لا يوجد أهداف شهرية نشطة هذا الشهر"

    numbers_text = (
        f"الكورس: {course['name']}\n"
        f"الشهر: {today.strftime('%Y-%m')}\n"
        f"دروس مكتملة هذا الشهر: {len(done_this_month)}\n"
        f"نسبة الإجابات الصحيحة: {correct_line}\n"
        f"مفاهيم ضعيفة (أجاب عليها غلط): {', '.join(weak) if weak else 'لا يوجد'}\n"
        f"أحداث مجدولة بالتقويم هذا الشهر: {len(events)} (منها {len(session_events)} جلسة مذاكرة)\n"
        f"تقدم الأهداف الشهرية: {goals_line}"
    )

    caption = await _generate_caption(MONTHLY_SYSTEM, numbers_text, texts.MONTHLY_REPORT_FALLBACK)
    header = texts.MONTHLY_REPORT_HEADER.format(course_name=course["name"], month=today.strftime("%Y-%m"))

    chart = _bar_chart_png(
        ["Done", "Correct", "Wrong", "Cal.Events"],
        [len(done_this_month), correct, max(graded_total - correct, 0), len(events)],
    )
    sections = [
        ("Summary", [
            ("Lessons completed", str(len(done_this_month))),
            ("Correct answers", f"{correct}/{graded_total}"),
            ("Weak concepts", str(len(weak))),
            ("Calendar events", str(len(events))),
            ("Study-block sessions", str(len(session_events))),
        ]),
    ]
    if goal_progress:
        sections.append((
            "Monthly goals",
            [(f"Goal {i + 1}", f"{pct}%" if pct is not None else "-") for i, (_, pct) in enumerate(goal_progress)],
        ))

    pdf_bytes = _build_pdf(
        f"Rafeeq - Monthly Report - {today.strftime('%Y-%m')}",
        datetime.now(settings.tz).strftime("%Y-%m-%d %H:%M"),
        sections, chart,
    )
    document = BufferedInputFile(pdf_bytes, filename=f"monthly_report_{today.strftime('%Y_%m')}.pdf")
    await bot.send_document(settings.my_chat_id, document=document, caption=f"{header}\n\n{caption}")
    logger.info("أُرسل التقرير الشهري")


# ---------- التقرير الربعي ----------

QUARTERLY_SYSTEM = (
    "أنت رفيق، بوت متابعة تعليمي. اكتب رسالة تقرير ربعي قصيرة (5-6 أسطر) بالعربي، "
    "بنبرة صديق مباشر وصريح لا متحمّس. اعتمد فقط على الأرقام والأسماء والتوصيات "
    "المحسوبة المعطاة لك حرفياً — ممنوع تختلق أي رقم. لكل هدف متأخر مذكور بالمعطيات "
    "توصية محسوبة (إسقاط أو تمديد) — التزم بنفس نوع التوصية بالضبط ولا تغيّره ولا "
    "تضف توصية لهدف غير مذكور كمتأخر. غطِّ: تقدم كل هدف ربعي، الكورسات المكتملة، "
    "المقارنة بالربع السابق، والتوصيات.\n"
    'أرجع JSON فقط: {"message": "..."}'
)


async def build_quarterly_report(bot: Bot) -> None:
    """يُستدعى نهاية كل ربع (آخر يوم بمارس/يونيو/سبتمبر/ديسمبر)."""
    today = datetime.now(settings.tz).date()
    q_start, q_end = goals.quarter_bounds(today)
    prev_start, prev_end = goals.quarter_bounds(q_start - timedelta(days=1))

    quarterly_goals = [
        g for g in await db.list_goals(status=None)
        if g["type"] == "quarterly" and date.fromisoformat(g["period_start"]) == q_start
    ]

    goal_lines = []
    recommendation_lines = []
    for g in quarterly_goals:
        actual = await goals.goal_progress_pct(g)
        expected = goals.expected_progress_pct(g)
        actual_text = f"{actual}%" if actual is not None else "غير متوفر"
        goal_lines.append(f"{g['title']}: فعلي {actual_text} / متوقع حسب الوقت {expected}%")

        if actual is None or expected - actual < goals.LAGGING_THRESHOLD_PCT:
            continue
        days_left = (date.fromisoformat(g["period_end"]) - today).days
        verdict = "إسقاط" if days_left < 14 else "تمديد"
        plan = await goals.goal_catchup_plan(g)
        if plan:
            recommendation_lines.append(
                f"{g['title']}: متأخر (فعلي {actual}% مقابل {expected}% متوقع) — "
                f"التوصية المحسوبة: {verdict}. باقي {plan['remaining']} {plan['unit']} "
                f"خلال {plan['days_left']} يوم (~{plan['pace_per_week']} بالأسبوع لو مُدِّد)."
            )
        else:
            recommendation_lines.append(
                f"{g['title']}: متأخر (فعلي {actual}% مقابل {expected}% متوقع) — "
                f"التوصية المحسوبة: {verdict}."
            )

    courses_done = await _courses_completed_in_range(q_start, q_end)
    lessons_this_q = await _lessons_done_across_courses(q_start, q_end)
    lessons_prev_q = await _lessons_done_across_courses(prev_start, prev_end)

    numbers_text = (
        f"الربع الحالي: {q_start.isoformat()} إلى {q_end.isoformat()}\n"
        f"دروس مكتملة هذا الربع (كل الكورسات): {lessons_this_q}\n"
        f"دروس مكتملة الربع السابق: {lessons_prev_q}\n"
        f"كورسات اكتملت بالكامل هذا الربع: {', '.join(courses_done) if courses_done else 'لا يوجد'}\n"
        f"تقدم الأهداف الربعية: {'؛ '.join(goal_lines) if goal_lines else 'لا يوجد أهداف ربعية هذا الربع'}\n"
        f"توصيات محسوبة للأهداف المتأخرة: {'؛ '.join(recommendation_lines) if recommendation_lines else 'لا يوجد أهداف متأخرة بشكل ملحوظ'}"
    )

    caption = await _generate_caption(QUARTERLY_SYSTEM, numbers_text, texts.QUARTERLY_REPORT_FALLBACK)
    quarter_label = f"{q_start.year}-Q{(q_start.month - 1) // 3 + 1}"
    header = texts.QUARTERLY_REPORT_HEADER.format(quarter=quarter_label)

    chart = _bar_chart_png(["This Q", "Prev Q"], [lessons_this_q, lessons_prev_q])
    sections = [
        ("Summary", [
            ("Lessons this quarter", str(lessons_this_q)),
            ("Lessons previous quarter", str(lessons_prev_q)),
            ("Courses completed", str(len(courses_done))),
            ("Lagging goals", str(len(recommendation_lines))),
        ]),
    ]
    if quarterly_goals:
        goal_rows = []
        for i, g in enumerate(quarterly_goals):
            actual = await goals.goal_progress_pct(g)
            expected = goals.expected_progress_pct(g)
            goal_rows.append((f"Goal {i + 1}", f"{actual if actual is not None else '-'}% / exp {expected}%"))
        sections.append(("Quarterly goals", goal_rows))

    pdf_bytes = _build_pdf(
        f"Rafeeq - Quarterly Report - {quarter_label}",
        datetime.now(settings.tz).strftime("%Y-%m-%d %H:%M"),
        sections, chart,
    )
    document = BufferedInputFile(pdf_bytes, filename=f"quarterly_report_{quarter_label}.pdf")
    await bot.send_document(settings.my_chat_id, document=document, caption=f"{header}\n\n{caption}")
    logger.info("أُرسل التقرير الربعي")


# ---------- التقرير السنوي ----------

ANNUAL_SYSTEM = (
    "أنت رفيق، بوت متابعة تعليمي. اكتب رسالة تقرير سنوي بالعربي (7-9 أسطر)، بنبرة "
    "صديق مباشر ومتأمل لا متحمّس. اعتمد فقط على الأرقام والقوائم المعطاة لك حرفياً "
    "— ممنوع تختلق أي رقم أو إنجاز غير مذكور. لـ'أكبر إنجاز' اختر واحداً فقط من "
    "قائمة 'إنجازات محتملة' المعطاة حرفياً، لا تخترع إنجازاً غير موجود فيها ولو "
    "القائمة فاضية قل إنه ما فيه إنجاز بارز مسجّل بدل الاختلاق. غطِّ: ملخص المسار، "
    "أكبر إنجاز (من القائمة فقط)، أوضح نمط تعثّر، واقترح 3 أهداف واقعية للسنة "
    "القادمة مبنية فقط على بيانات الأداء المعطاة (الكورسات الناقصة والمفاهيم "
    "المتكررة الضعيفة).\n"
    'أرجع JSON فقط: {"message": "..."}'
)


async def build_annual_report(bot: Bot) -> None:
    """يُستدعى 31 ديسمبر: ملخص السنة كاملة عبر كل الكورسات والأهداف."""
    today = datetime.now(settings.tz).date()

    all_courses = await db.list_courses()
    course_stats: list[tuple[str, int]] = []
    monthly_counts = [0] * 12
    weak_all: list[str] = []

    for course in all_courses:
        lessons = await db.get_lessons_with_progress(course["id"])
        if not lessons:
            continue
        done = sum(1 for lesson in lessons if db.lesson_status(lesson) == "done")
        course_stats.append((course["name"], round(100 * done / len(lessons))))
        weak_all.extend(_weak_concepts(lessons))
        for lesson in lessons:
            prog = (lesson.get("progress") or [None])[0]
            if not prog or prog.get("status") != "done" or not prog.get("completed_at"):
                continue
            dt = datetime.fromisoformat(prog["completed_at"]).astimezone(settings.tz)
            if dt.year == today.year:
                monthly_counts[dt.month - 1] += 1

    lessons_this_year = sum(monthly_counts)

    year_goals = [
        g for g in await db.list_goals(status=None)
        if date.fromisoformat(g["period_start"]).year == today.year
    ]
    achieved_goals = []
    for g in year_goals:
        pct = await goals.goal_progress_pct(g)
        if pct is not None and pct >= 100:
            achieved_goals.append(g["title"])

    streak_row = await db.get_streak_row()
    rows = await db.get_analytics_log(since=date(today.year, 1, 1))
    busiest_day = _busiest_weekday(rows)

    weak_counts = Counter(weak_all)
    recurring_weak = [concept for concept, count in weak_counts.items() if count >= 2]
    incomplete_courses = [(name, pct) for name, pct in course_stats if pct < 100]

    achievements_candidates = []
    if streak_row.get("longest_streak"):
        achievements_candidates.append(f"أطول ستريك: {streak_row['longest_streak']} يوم")
    for name, pct in course_stats:
        if pct == 100:
            achievements_candidates.append(f'أكمل كورس "{name}" بالكامل (100%)')
    for title in achieved_goals:
        achievements_candidates.append(f'حقق هدف "{title}" بالكامل')

    numbers_text = (
        f"السنة: {today.year}\n"
        f"دروس مكتملة هذه السنة (كل الكورسات): {lessons_this_year}\n"
        f"حالة الكورسات: {('؛ '.join(f'{n} {p}%' for n, p in course_stats)) or 'لا يوجد'}\n"
        f"أهداف تحققت بالكامل هذه السنة: {', '.join(achieved_goals) if achieved_goals else 'لا يوجد'}\n"
        f"إنجازات محتملة (اختر واحداً منها فقط): "
        f"{'؛ '.join(achievements_candidates) if achievements_candidates else 'لا يوجد إنجاز بارز مسجّل'}\n"
        f"أوضح نمط تعثّر: {f'أكثر يوم تخطّي هو {busiest_day}' if busiest_day else 'لا يوجد نمط واضح'}\n"
        f"مفاهيم تعثّر متكرر: {', '.join(recurring_weak) if recurring_weak else 'لا يوجد'}\n"
        f"كورسات لسا ما خلصت: "
        f"{('؛ '.join(f'{n} {p}%' for n, p in incomplete_courses)) if incomplete_courses else 'لا يوجد'}"
    )

    caption = await _generate_caption(ANNUAL_SYSTEM, numbers_text, texts.ANNUAL_REPORT_FALLBACK)
    header = texts.ANNUAL_REPORT_HEADER.format(year=today.year)

    chart = _bar_chart_png([str(i) for i in range(1, 13)], monthly_counts)
    sections = [
        ("Summary", [
            ("Lessons completed this year", str(lessons_this_year)),
            ("Courses tracked", str(len(course_stats))),
            ("Courses completed (100%)", str(sum(1 for _, p in course_stats if p == 100))),
            ("Goals achieved this year", str(len(achieved_goals))),
            ("Longest streak", str(streak_row.get("longest_streak") or 0)),
        ]),
    ]
    if course_stats:
        sections.append(("Courses", [(name, f"{pct}%") for name, pct in course_stats]))

    pdf_bytes = _build_pdf(
        f"Rafeeq - Annual Report - {today.year}",
        datetime.now(settings.tz).strftime("%Y-%m-%d %H:%M"),
        sections, chart,
    )
    document = BufferedInputFile(pdf_bytes, filename=f"annual_report_{today.year}.pdf")
    await bot.send_document(settings.my_chat_id, document=document, caption=f"{header}\n\n{caption}")
    logger.info("أُرسل التقرير السنوي")


# ---------- /dashboard ----------

async def build_dashboard_text() -> str:
    settings_row = await db.get_settings_row()
    course_id = settings_row.get("active_course_id")
    today = datetime.now(settings.tz).date()

    if course_id:
        course = await db.get_course(course_id)
        lessons = await db.get_lessons_with_progress(course_id)
        done = sum(1 for lesson in lessons if db.lesson_status(lesson) == "done")
        pct = round(100 * done / len(lessons)) if lessons else 0
        course_line = texts.DASHBOARD_COURSE.format(name=course["name"], pct=pct)
    else:
        course_line = texts.DASHBOARD_NO_COURSE

    streak_row = await db.get_streak_row()
    streak = db.effective_streak(streak_row, today)

    events_lines = texts.DASHBOARD_NO_EVENTS
    try:
        now = datetime.now(settings.tz)
        upcoming = (await gcal.list_events(now, now + timedelta(days=30)))[:3]
        if upcoming:
            events_lines = "\n".join(
                f"  - {event['title']} — {event['start_at'].strftime('%Y-%m-%d %H:%M')}"
                for event in upcoming
            )
    except gcal.CalendarError:
        events_lines = texts.DASHBOARD_CALENDAR_UNAVAILABLE

    quarterly_goals = [g for g in await db.list_goals(status="active") if g["type"] == "quarterly"]
    goals_lines = texts.DASHBOARD_NO_GOALS
    if quarterly_goals:
        lines = []
        for g in quarterly_goals:
            pct = await goals.goal_progress_pct(g)
            lines.append(f"  - {g['title']}: {pct}%" if pct is not None else f"  - {g['title']}: —")
        goals_lines = "\n".join(lines)

    return texts.DASHBOARD.format(
        course_line=course_line, streak=streak, events_lines=events_lines, goals_lines=goals_lines,
    )

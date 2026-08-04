"""التقرير الأسبوعي: خريطة PNG لحالة الدروس + رسالة يولّدها LLM من أرقام الأسبوع الفعلية.

ملاحظة تصميم: النص العربي (اسم الكورس، رسالة LLM) يُرسل في تعليق الصورة
(caption) وليس داخل بكسلات PNG — خط Pillow الافتراضي ما يدعم رسم عربي
(بدون تشكيل/اتصال حروف صحيح)، فالصورة تقتصر على الشبكة اللونية وأرقام
إنجليزية (النسبة والستريك) وهذي آمنة بأي خط.
"""

import io
import logging
from datetime import datetime

from aiogram import Bot
from aiogram.types import BufferedInputFile
from PIL import Image, ImageDraw, ImageFont

from bot import texts
from core import analytics, db, llm
from core.settings import settings

logger = logging.getLogger(__name__)

CELL_SIZE = 64
CELL_GAP = 10
COLUMNS = 6
HEADER_HEIGHT = 70
MARGIN = 20

COLOR_DONE = (76, 175, 80)      # أخضر
COLOR_PENDING = (176, 176, 176)  # رمادي (يشمل started أيضاً)
COLOR_SKIPPED = (229, 57, 53)    # أحمر
COLOR_BG = (255, 255, 255)
COLOR_TEXT = (30, 30, 30)

WEEKLY_SYSTEM = (
    "أنت رفيق، بوت متابعة درس يومي. اكتب رسالة تقرير أسبوعي قصيرة (3-4 أسطر) بالعربي، "
    "بنبرة صديق مباشر لا متحمّس ولا قاسي. اعتمد فقط على الأرقام الفعلية المعطاة لك — "
    "لا تخترع أرقام أو أحداث غير مذكورة. اذكر نقطة قوة حقيقية واحدة ونقطة ضعف حقيقية واحدة "
    "من أرقام هذا الأسبوع تحديداً. "
    'أرجع JSON فقط بهذا الشكل بالضبط: {"message": "..."}'
)


def _load_font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _lesson_color(status: str) -> tuple[int, int, int]:
    if status == "done":
        return COLOR_DONE
    if status == "skipped":
        return COLOR_SKIPPED
    return COLOR_PENDING


def generate_map_image(lessons: list[dict], completion_pct: int, streak: int) -> bytes:
    """يبني شبكة مربعات (أخضر=done، رمادي=pending/started، أحمر=skipped)."""
    rows = max(1, -(-len(lessons) // COLUMNS))  # سقف القسمة
    width = MARGIN * 2 + COLUMNS * CELL_SIZE + (COLUMNS - 1) * CELL_GAP
    height = HEADER_HEIGHT + MARGIN * 2 + rows * CELL_SIZE + (rows - 1) * CELL_GAP

    img = Image.new("RGB", (width, height), COLOR_BG)
    draw = ImageDraw.Draw(img)

    header_font = _load_font(28)
    cell_font = _load_font(20)

    header_text = f"{completion_pct}%   streak {streak}"
    draw.text((MARGIN, 20), header_text, fill=COLOR_TEXT, font=header_font)

    for index, lesson in enumerate(lessons):
        col, row = index % COLUMNS, index // COLUMNS
        x0 = MARGIN + col * (CELL_SIZE + CELL_GAP)
        y0 = HEADER_HEIGHT + MARGIN + row * (CELL_SIZE + CELL_GAP)
        x1, y1 = x0 + CELL_SIZE, y0 + CELL_SIZE

        status = db.lesson_status(lesson)
        draw.rounded_rectangle([x0, y0, x1, y1], radius=10, fill=_lesson_color(status))

        label = str(lesson["lesson_no"])
        bbox = draw.textbbox((0, 0), label, font=cell_font)
        text_w, text_h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text(
            (x0 + (CELL_SIZE - text_w) / 2, y0 + (CELL_SIZE - text_h) / 2 - bbox[1]),
            label, fill=(255, 255, 255), font=cell_font,
        )

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def _build_weekly_caption(course_name: str, stats: dict) -> str:
    user = (
        f"كورس: {course_name}\n"
        f"دروس أنجزها هذا الأسبوع: {stats['done']}\n"
        f"دروس تخطّاها: {stats['skipped']}\n"
        f"أيام نجاة استخدمها (تخطّى بس حافظ على الستريك): {stats['survival_days']}\n"
        f"متوسط دقائق الرد: {stats['avg_response_minutes'] if stats['avg_response_minutes'] is not None else 'غير متوفر'}\n"
        f"نسبة الأيام اللي بدأ فيها بدون تذكير: "
        f"{stats['started_without_nudge_pct'] if stats['started_without_nudge_pct'] is not None else 'غير متوفر'}%"
    )
    try:
        result = await llm.chat(WEEKLY_SYSTEM, user)
        message = (result.get("message") or "").strip()
        return message or texts.WEEKLY_REPORT_FALLBACK
    except llm.LlmError:
        logger.warning("فشل توليد رسالة التقرير الأسبوعي عبر LLM — استخدام نص افتراضي")
        return texts.WEEKLY_REPORT_FALLBACK


async def send_weekly_report(bot: Bot) -> None:
    """يُستدعى كل أحد 20:00: يبني الخريطة + رسالة LLM ويرسلهم للمستخدم."""
    settings_row = await db.get_settings_row()
    course_id = settings_row.get("active_course_id")
    if not course_id:
        logger.info("لا يوجد كورس نشط — تخطي التقرير الأسبوعي")
        return

    course = await db.get_course(course_id)
    lessons = await db.get_lessons_with_progress(course_id)
    if not lessons:
        return

    statuses = [db.lesson_status(lesson) for lesson in lessons]
    completion_pct = round(100 * statuses.count("done") / len(statuses))
    streak_row = await db.get_streak_row()
    streak = db.effective_streak(streak_row, datetime.now(settings.tz).date())

    png_bytes = generate_map_image(lessons, completion_pct, streak)
    stats = await analytics.week_summary(course_id, datetime.now(settings.tz).date())
    caption = await _build_weekly_caption(course["name"], stats)

    full_caption = texts.WEEKLY_REPORT_HEADER.format(course_name=course["name"]) + "\n\n" + caption
    photo = BufferedInputFile(png_bytes, filename="weekly_map.png")
    await bot.send_photo(settings.my_chat_id, photo=photo, caption=full_caption)
    logger.info("أُرسل التقرير الأسبوعي")

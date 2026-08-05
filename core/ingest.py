"""استيعاب الملفات كمصدر كورس: PDF/صورة/.md/.txt → خطة دروس يومية عبر LLM.

تدفق العمل:
1) handle_file() يستخرج نص الملف (pypdf لـ PDF، Gemini Vision لصورة أو PDF ممسوح
   ضوئياً، قراءة مباشرة لـ md/txt)، يولّد خطة عبر LLM ويعرضها بأزرار
   [اعتمد الخطة ✅] [عدّل] [ألغِ].
2) الخطة المعروضة تُخزّن في جدول pending_plans (مع كاش بالذاكرة) بانتظار قرار
   المستخدم. عكس بقية حالات المحادثة القصيرة (core.agent._pending و
   core.progress._pending_survival) هذي تستاهل تخزيناً دائماً: بينها وبين
   قرار المستخدم يمر توليد LLM طويل وممكن دقائق، وفقدانها يعني إعادة رفع
   الملف وإعادة التوليد من الصفر — وهذا صار فعلياً بالتشغيل.
3) approve_plan() ينشئ الكورس والدروس ويجعله النشط ويربط الملف في sources.
   apply_edit() يعيد التوليد بملاحظة المستخدم. cancel_plan() يمسح الخطة المعلّقة.
"""

import io
import logging

import fitz
from aiogram.types import Message
from pypdf import PdfReader

from bot import keyboards, texts
from core import db, llm

logger = logging.getLogger(__name__)

MIN_LESSONS = 10
MAX_LESSONS = 30
MAX_CONTENT_CHARS = 60_000

# كاش بالذاكرة فوق جدول pending_plans (المصدر الدائم). قبل كذا كانت الخطة بالذاكرة
# فقط، فأي إعادة تشغيل بين عرض الخطة وضغط [اعتمد الخطة] تضيّعها ويرد البوت
# "ما عندي خطة كورس بانتظار قرارك" — وهذا صار فعلياً بالتشغيل.
# chat_id -> {"course_name", "lessons", "file_type", "telegram_file_id", "title",
#             "extracted_text", "awaiting_edit"}
_pending: dict[int, dict] = {}


async def _load_plan(chat_id: int) -> dict | None:
    """الخطة المعلّقة من الكاش، وإلا من قاعدة البيانات (بعد إعادة تشغيل مثلاً)."""
    if chat_id in _pending:
        return _pending[chat_id]

    try:
        row = await db.get_pending_plan(chat_id)
    except db.DbError:
        logger.warning("تعذّر قراءة الخطة المعلّقة من قاعدة البيانات")
        return None

    if row is None:
        return None

    plan = {
        "course_name": row["course_name"],
        "lessons": row["lessons"],
        "file_type": row.get("file_type"),
        "telegram_file_id": row.get("telegram_file_id"),
        "title": row.get("title"),
        "extracted_text": row.get("extracted_text"),
        "awaiting_edit": bool(row.get("awaiting_edit")),
    }
    _pending[chat_id] = plan
    return plan


async def _store_plan(chat_id: int, plan: dict) -> None:
    """يحفظ الخطة بالكاش والقاعدة. فشل القاعدة ما يوقف التدفق — الكاش يكفي للجلسة الحالية."""
    _pending[chat_id] = plan
    try:
        await db.save_pending_plan(chat_id, plan)
    except db.DbError:
        logger.warning("تعذّر حفظ الخطة المعلّقة — بتضيع لو أعاد البوت التشغيل قبل الاعتماد")


async def _forget_plan(chat_id: int) -> dict | None:
    """يمسح الخطة المعلّقة من الكاش والقاعدة ويرجّعها (أو None لو ما فيه)."""
    plan = await _load_plan(chat_id)
    _pending.pop(chat_id, None)
    try:
        await db.delete_pending_plan(chat_id)
    except db.DbError:
        logger.warning("تعذّر مسح الخطة المعلّقة من قاعدة البيانات")
    return plan


PLAN_SYSTEM = (
    "أنت مساعد يحوّل محتوى ملف تعليمي إلى خطة كورس مقسّمة لدروس يومية قصيرة. "
    "اقرأ المحتوى وولّد خطة دروس تتبع القواعد التالية بدقة:\n"
    "- كل درس لا يتجاوز 15 دقيقة.\n"
    "- الدروس متسلسلة منطقياً من الأساسيات للأصعب.\n"
    "- كل درس فيه سؤال تحقق عملي (يطبّق الفكرة لا يحفظها) مع إجابة نموذجية.\n"
    "- كل النصوص بالعربية.\n"
    "- عدد الدروس بين 10 و 30.\n"
    "لو وصلتك ملاحظة تعديل من المستخدم على خطة سابقة، طبّقها وأعد توليد الخطة كاملة.\n"
    "\n"
    "أرجع JSON فقط بهذا الشكل بالضبط، بدون أي نص خارجه:\n"
    '{"course_name": "...", "lessons": ['
    '{"lesson_no": 1, "title": "...", "concept": "...", "minutes": 10, '
    '"check_question": "...", "answer_key": "...", "url": ""}]}'
)


def _read_document(message: Message) -> tuple[str, str] | None:
    """يرجع (نوع_الملف, العنوان) أو None لو النوع غير مدعوم."""
    doc = message.document
    name = (doc.file_name or "ملف").lower()
    title = doc.file_name or "ملف"
    if doc.mime_type == "application/pdf" or name.endswith(".pdf"):
        return "pdf", title
    if name.endswith(".md"):
        return "md", title
    if doc.mime_type == "text/plain" or name.endswith(".txt"):
        return "txt", title
    return None


async def _extract_pdf_via_vision(data: bytes) -> str:
    pdf = fitz.open(stream=data, filetype="pdf")
    parts = []
    for page in pdf:
        pix = page.get_pixmap(dpi=150)
        text = await llm.vision_extract_text(pix.tobytes("png"), "image/png")
        if text:
            parts.append(text)
    return "\n\n".join(parts).strip()


async def _extract_text(file_type: str, data: bytes) -> str:
    if file_type in ("md", "txt"):
        return data.decode("utf-8", errors="replace").strip()

    reader = PdfReader(io.BytesIO(data))
    text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    if text:
        return text
    logger.info("PDF بدون نص مستخرج، التحويل لمسار Gemini Vision (ممسوح ضوئياً)")
    return await _extract_pdf_via_vision(data)


async def _generate_plan(content: str, note: str | None = None) -> dict:
    content = content[:MAX_CONTENT_CHARS]
    user_msg = content
    if note:
        user_msg = f"{content}\n\n---\nملاحظة تعديل من المستخدم على الخطة السابقة، طبّقها: {note}"
    plan = await llm.chat(PLAN_SYSTEM, user_msg)
    lessons = (plan.get("lessons") or [])[:MAX_LESSONS]
    plan["lessons"] = lessons
    return plan


def _format_plan_summary(plan: dict) -> str:
    lessons = plan.get("lessons") or []
    titles = "\n".join(
        f"{lesson.get('lesson_no', i + 1)}. {lesson.get('title', '')}"
        for i, lesson in enumerate(lessons[:5])
    )
    return texts.INGEST_PLAN_SUMMARY.format(
        course_name=plan.get("course_name") or "بدون اسم",
        count=len(lessons),
        titles=titles,
    )


async def handle_file(message: Message, is_photo: bool) -> None:
    """نقطة الدخول من bot/handlers.py عند وصول ملف بدون سياق تسليم درس شغّال."""
    chat_id = message.chat.id
    await message.answer(texts.INGEST_RECEIVED)

    try:
        if is_photo:
            file_id = message.photo[-1].file_id
            file = await message.bot.get_file(file_id)
            buf = io.BytesIO()
            await message.bot.download_file(file.file_path, destination=buf)
            file_type, title = "photo", "صورة"
            extracted = await llm.vision_extract_text(buf.getvalue(), "image/jpeg")
        else:
            parsed = _read_document(message)
            if parsed is None:
                await message.answer(texts.INGEST_UNSUPPORTED)
                return
            file_type, title = parsed
            file_id = message.document.file_id
            file = await message.bot.get_file(file_id)
            buf = io.BytesIO()
            await message.bot.download_file(file.file_path, destination=buf)
            extracted = await _extract_text(file_type, buf.getvalue())
    except llm.LlmQuotaError:
        logger.warning("حصة LLM منتهية أثناء استخراج محتوى الملف")
        await message.answer(texts.LLM_QUOTA_ERROR)
        return
    except llm.LlmError:
        logger.exception("فشل استخراج محتوى الملف عبر LLM")
        await message.answer(texts.INGEST_ERROR)
        return
    except Exception:
        logger.exception("فشل استخراج محتوى الملف")
        await message.answer(texts.INGEST_ERROR)
        return

    if not extracted.strip():
        await message.answer(texts.INGEST_EMPTY)
        return

    try:
        plan = await _generate_plan(extracted)
    except llm.LlmQuotaError:
        logger.warning("حصة LLM منتهية أثناء توليد خطة الكورس")
        await message.answer(texts.LLM_QUOTA_ERROR)
        return
    except llm.LlmError:
        logger.exception("فشل توليد خطة الكورس من الملف")
        await message.answer(texts.INGEST_ERROR)
        return

    if not plan.get("lessons"):
        await message.answer(texts.INGEST_EMPTY_PLAN)
        return

    await _store_plan(chat_id, {
        "course_name": plan.get("course_name") or title,
        "lessons": plan["lessons"],
        "file_type": file_type,
        "telegram_file_id": file_id,
        "title": title,
        "extracted_text": extracted,
        "awaiting_edit": False,
    })

    await message.answer(_format_plan_summary(plan), reply_markup=keyboards.course_plan_kb())


async def has_pending_plan(chat_id: int) -> bool:
    return await _load_plan(chat_id) is not None


async def is_awaiting_edit(chat_id: int) -> bool:
    plan = await _load_plan(chat_id)
    return bool(plan and plan.get("awaiting_edit"))


async def request_edit(chat_id: int) -> bool:
    """يُستدعى عند ضغط [عدّل]. يرجع False لو ما فيه خطة معلّقة أصلاً."""
    plan = await _load_plan(chat_id)
    if plan is None:
        return False
    plan["awaiting_edit"] = True
    await _store_plan(chat_id, plan)
    return True


async def apply_edit(chat_id: int, note: str) -> str:
    """يُستدعى برسالة المستخدم النصية بعد [عدّل]. يرجع نص الملخص الجديد أو رسالة خطأ."""
    pending = await _load_plan(chat_id)
    if pending is None:
        return texts.INGEST_NO_PENDING

    pending["awaiting_edit"] = False
    await _store_plan(chat_id, pending)

    try:
        plan = await _generate_plan(pending["extracted_text"], note=note)
    except llm.LlmQuotaError:
        logger.warning("حصة LLM منتهية أثناء إعادة توليد الخطة")
        return texts.LLM_QUOTA_ERROR
    except llm.LlmError:
        logger.exception("فشل إعادة توليد خطة الكورس بعد التعديل")
        return texts.INGEST_ERROR

    if not plan.get("lessons"):
        return texts.INGEST_EMPTY_PLAN

    pending["course_name"] = plan.get("course_name") or pending["course_name"]
    pending["lessons"] = plan["lessons"]
    await _store_plan(chat_id, pending)
    return _format_plan_summary(plan)


async def cancel_plan(chat_id: int) -> bool:
    return await _forget_plan(chat_id) is not None


async def approve_plan(chat_id: int) -> dict | None:
    """ينشئ الكورس والدروس فعلياً ويجعله النشط. يرجع {"name", "count"} أو None لو ما فيه خطة.

    يرفع db.DbError لو فشل الحفظ — والخطة تُستعاد كخطة معلّقة عشان المستخدم يقدر
    يعيد المحاولة بدل ما تضيع. اسم مكرر ما يعتبر فشلاً: db.create_course_unique
    يضيف رقماً للاسم بدل ما يوقف الإنشاء.
    """
    pending = await _forget_plan(chat_id)
    if pending is None:
        return None

    try:
        course = await db.create_course_unique(pending["course_name"])
        lessons_payload = [
            {
                "course_id": course["id"],
                "lesson_no": lesson.get("lesson_no", i + 1),
                "title": lesson.get("title") or f"درس {i + 1}",
                "url": lesson.get("url") or "",
                "minutes": lesson.get("minutes") or 15,
                "concept": lesson.get("concept") or "",
                "check_question": lesson.get("check_question") or "",
                "answer_key": lesson.get("answer_key") or "",
            }
            for i, lesson in enumerate(pending["lessons"])
        ]
        await db.upsert_lessons(lessons_payload)
        lessons = await db.get_lessons_with_progress(course["id"])
        await db.init_progress([lesson["id"] for lesson in lessons])
        await db.update_settings({"active_course_id": course["id"]})
    except db.DbError:
        await _store_plan(chat_id, pending)
        raise

    # حفظ نص المصدر إضافة مفيدة (ذاكرة الكورس) لكنها مو شرط لنجاح الإنشاء —
    # فشلها ما يلغي كورساً أُنشئ فعلاً وصار نشطاً.
    try:
        await db.create_source(
            course_id=course["id"],
            file_type=pending["file_type"],
            telegram_file_id=pending.get("telegram_file_id"),
            title=pending.get("title"),
            extracted_text=pending.get("extracted_text"),
        )
    except db.DbError:
        logger.warning("تعذّر حفظ مصدر الكورس id=%s (الكورس نفسه أُنشئ بنجاح)", course["id"])

    return {"name": course["name"], "count": len(lessons_payload)}

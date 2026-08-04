"""لوحات الأزرار (Inline Keyboards).

كل callback_data بصيغة موحّدة "entity:action:id" (id لو موجود)، مثل
"lesson:start:42". هذا يخلي معالجات bot/handlers.py تفرّز حسب entity:action
بدل تحليل نصوص حرة، ويسهّل إضافة أنماط جديدة بدون تعارض.
"""

from datetime import datetime

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import texts


def lesson_kb(lesson_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=texts.BTN_STARTED, callback_data=f"lesson:start:{lesson_id}")],
            [InlineKeyboardButton(text=texts.BTN_SKIP, callback_data=f"lesson:skip:{lesson_id}")],
        ]
    )


def skip_reason_kb(lesson_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=texts.BTN_REASON_TIRED, callback_data=f"lesson:skipreason:{lesson_id}:tired"),
                InlineKeyboardButton(text=texts.BTN_REASON_BUSY, callback_data=f"lesson:skipreason:{lesson_id}:busy"),
                InlineKeyboardButton(text=texts.BTN_REASON_HARD, callback_data=f"lesson:skipreason:{lesson_id}:hard"),
            ]
        ]
    )


def nudge_defer_kb(lesson_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=texts.BTN_DEFER, callback_data=f"nudge:defer:{lesson_id}")],
        ]
    )


def agent_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=texts.BTN_CONFIRM_YES, callback_data="agent:confirm:yes"),
                InlineKeyboardButton(text=texts.BTN_CONFIRM_NO, callback_data="agent:confirm:no"),
            ]
        ]
    )


def goal_checkin_kb(goal_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=texts.BTN_CHECKIN_PLUS1, callback_data=f"goal:checkin:{goal_id}:1"),
                InlineKeyboardButton(text=texts.BTN_CHECKIN_PLUS5, callback_data=f"goal:checkin:{goal_id}:5"),
                InlineKeyboardButton(text=texts.BTN_CHECKIN_NONE, callback_data=f"goal:checkin:{goal_id}:0"),
            ]
        ]
    )


def mentor_course_kb(course_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=texts.BTN_COURSE_CONTINUE, callback_data=f"mentor:continue:{course_id}"),
                InlineKeyboardButton(text=texts.BTN_COURSE_REDUCE, callback_data=f"mentor:reduce:{course_id}"),
                InlineKeyboardButton(text=texts.BTN_COURSE_CLOSE, callback_data=f"mentor:close:{course_id}"),
            ]
        ]
    )


def event_choice_kb(events: list[dict], offer_create: bool = False) -> InlineKeyboardMarkup:
    """قائمة أحداث (صفوف calendar_events خام — start_at نص ISO) يختار المستخدم منها
    (تطابقات متعددة، أو أقرب الأحداث كاقتراح لما ما نلقى تطابقاً). offer_create يضيف
    زر "أنشئه جديد" (لـ update_event بدون تطابق فقط). callback_data يحمل id الحدث
    الفعلي بالجدول — لا حالة وسيطة تُفقد لو أعاد البوت التشغيل بينهما."""
    rows = [
        [InlineKeyboardButton(
            text=f"{event['title']} — {datetime.fromisoformat(event['start_at']).strftime('%Y-%m-%d %H:%M')}",
            callback_data=f"agent:pick:{event['id']}",
        )]
        for event in events
    ]
    if offer_create:
        rows.append([InlineKeyboardButton(text=texts.BTN_EVENT_CREATE_INSTEAD, callback_data="agent:createinstead")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def event_restore_kb(event_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=texts.BTN_EVENT_RESTORE, callback_data=f"agent:restore:{event_id}")],
        ]
    )


def course_plan_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=texts.BTN_COURSE_APPROVE, callback_data="course:approve"),
                InlineKeyboardButton(text=texts.BTN_COURSE_EDIT, callback_data="course:edit"),
                InlineKeyboardButton(text=texts.BTN_COURSE_CANCEL, callback_data="course:cancel"),
            ]
        ]
    )

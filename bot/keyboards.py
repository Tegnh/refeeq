"""لوحات الأزرار (Inline Keyboards)."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import texts


def lesson_kb(lesson_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=texts.BTN_STARTED, callback_data=f"lesson_started:{lesson_id}")],
            [InlineKeyboardButton(text=texts.BTN_SKIP, callback_data=f"lesson_skip:{lesson_id}")],
        ]
    )


def skip_reason_kb(lesson_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=texts.BTN_REASON_TIRED, callback_data=f"skip_reason:{lesson_id}:tired"),
                InlineKeyboardButton(text=texts.BTN_REASON_BUSY, callback_data=f"skip_reason:{lesson_id}:busy"),
                InlineKeyboardButton(text=texts.BTN_REASON_HARD, callback_data=f"skip_reason:{lesson_id}:hard"),
            ]
        ]
    )


def nudge_defer_kb(lesson_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=texts.BTN_DEFER, callback_data=f"nudge_defer:{lesson_id}")],
        ]
    )


def agent_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=texts.BTN_CONFIRM_YES, callback_data="agent_confirm:yes"),
                InlineKeyboardButton(text=texts.BTN_CONFIRM_NO, callback_data="agent_confirm:no"),
            ]
        ]
    )

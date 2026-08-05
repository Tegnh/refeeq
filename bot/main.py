"""نقطة تشغيل البوت: python -m bot.main

ترتيب الإقلاع مقصود:
1) فحص سكيما قاعدة البيانات — لو ناقصة نبلّغ المستخدم برسالة واضحة تقول له وش
   يشغّل بدل ما يكتشفها لاحقاً كـ"خطأ تقني" مع كل أمر.
2) أخذ قفل "نسخة واحدة" — لو فيه نسخة ثانية حيّة ننتظرها بهدوء بدل ما نتزاحم
   معها على getUpdates (سبب TelegramConflictError والردود المكررة).
3) تشغيل الجدولة ثم الاستقبال.
"""

import asyncio
import logging

from aiogram import Bot, Dispatcher

from bot import texts
from bot.handlers import router
from core import db, lock
from core.scheduler import (
    schedule_next_send,
    scheduler,
    start_annual_report,
    start_goal_checkin,
    start_job_poller,
    start_mentor_check,
    start_monthly_report,
    start_quarterly_report,
    start_weekly_report,
)
from core.settings import settings

logger = logging.getLogger(__name__)

BOT_COMMANDS = [
    ("today", "درس اليوم الآن"),
    ("stats", "ملخص تقدمك"),
    ("insights", "نظرة على نمطك"),
    ("goals", "شجرة أهدافك"),
    ("dashboard", "بطاقة سريعة"),
    ("pause", "وقّف التذكير كم يوم"),
    ("health", "فحص حالة البوت"),
]


async def _announce_schema_problems(bot: Bot, problems: list[str]) -> None:
    """يرسل مشاكل السكيما للمستخدم مرة عند الإقلاع — أول من يحتاج يعرفها هو صاحب البوت."""
    detail = "\n".join(f"  - {problem}" for problem in problems[:12])
    try:
        await bot.send_message(settings.my_chat_id, texts.DB_SCHEMA_BROKEN.format(problems=detail))
    except Exception:
        logger.exception("تعذّر إبلاغ المستخدم بمشاكل السكيما")


async def _set_bot_commands(bot: Bot) -> None:
    from aiogram.types import BotCommand

    try:
        await bot.set_my_commands([BotCommand(command=cmd, description=desc) for cmd, desc in BOT_COMMANDS])
    except Exception:
        logger.warning("تعذّر ضبط قائمة الأوامر عند تليجرام (غير مؤثر على التشغيل)")


async def main() -> None:
    bot = Bot(token=settings.bot_token)
    dp = Dispatcher()
    dp.include_router(router)

    problems = await db.check_schema()

    def _on_lock_lost() -> None:
        """نسخة ثانية سحبت القفل: نوقف الاستقبال بهدوء بدل ما نتصارع معها على getUpdates."""
        async def _stop() -> None:
            try:
                await dp.stop_polling()
            except RuntimeError:
                logger.warning("طُلب إيقاف الاستقبال وهو غير شغّال أصلاً")

        asyncio.create_task(_stop())

    instance_lock = lock.InstanceLock()
    await instance_lock.acquire()
    instance_lock.start_heartbeat(on_lost=_on_lock_lost)

    # بعد القفل عمداً: النسخة المنتظرة ما ترسل تحذيراً مكرراً لنفس المشكلة.
    if problems:
        await _announce_schema_problems(bot, problems)

    scheduler.start()
    await schedule_next_send(bot)
    start_job_poller(bot)
    start_weekly_report(bot)
    start_goal_checkin(bot)
    start_monthly_report(bot)
    start_quarterly_report(bot)
    start_annual_report(bot)
    start_mentor_check(bot)

    await _set_bot_commands(bot)
    logger.info(
        "رفيق اشتغل — المنطقة الزمنية %s، النسخة %s",
        settings.timezone_name, instance_lock.instance_id,
    )
    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        await instance_lock.release()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    asyncio.run(main())

"""نقطة تشغيل البوت: python -m bot.main"""

import asyncio
import logging

from aiogram import Bot, Dispatcher

from bot.handlers import router
from core import db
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


async def main() -> None:
    bot = Bot(token=settings.bot_token)
    dp = Dispatcher()
    dp.include_router(router)

    scheduler.start()
    await schedule_next_send(bot)
    start_job_poller(bot)
    start_weekly_report(bot)
    start_goal_checkin(bot)
    start_monthly_report(bot)
    start_quarterly_report(bot)
    start_annual_report(bot)
    start_mentor_check(bot)

    logger.info("رفيق اشتغل — المنطقة الزمنية %s", settings.timezone_name)
    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        await db.close()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    asyncio.run(main())

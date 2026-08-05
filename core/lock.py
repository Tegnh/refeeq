"""قفل "نسخة واحدة فقط" لبوت تليجرام، مخزَّن في قاعدة البيانات (جدول bot_lock).

المشكلة اللي يحلّها: تليجرام يسمح بـ getUpdates واحد فقط لكل بوت. لما تشتغل
نسختان (نسخة Railway قديمة ما ماتت بعد + نسخة جديدة، أو تشغيل محلي بنفس التوكن)
تصير:
- TelegramConflictError متكرر باللوق ("terminated by other getUpdates request")
- ردود مكررة بنفس المحادثة، لأن التحديث اللي ما تأكّد استلامه يُعاد تسليمه للنسخة الثانية
- حالة محادثة ضايعة: نسخة تعرض خطة الكورس ونسخة ثانية تستلم ضغطة [اعتمد]

الحل: صف واحد (id=1) فيه instance_id و heartbeat_at. النسخة الحيّة تجدّد النبضة
كل HEARTBEAT_SECONDS. أي نسخة ثانية تشوف قفلاً حيّاً فتنتظر بهدوء (بلا polling
ولا تزاحم) حتى تسقط النبضة LEASE_SECONDS بدون تجديد — وقتها تتسلم مكانها تلقائياً.
يعني: نشر متدرّج يشتغل بدون تصادم، ونسخة احتياطية تتولى خلال دقيقتين لو ماتت الأولى.

لو جدول bot_lock نفسه غير موجود (سكيما ما انترقّت بعد) نكمل بدون قفل مع تحذير —
القفل تحسين موثوقية، مو شرط تشغيل.
"""

import asyncio
import logging
import os
import socket
import uuid
from datetime import datetime, timedelta

from core import db
from core.settings import settings

logger = logging.getLogger(__name__)

LEASE_SECONDS = 120       # قفل ما تجدّدت نبضته خلال هذي المدة يُعتبر ميتاً
HEARTBEAT_SECONDS = 40    # تجديد النبضة (ثلث المهلة — يتحمّل فشل تجديدين متتاليين)
WAIT_RETRY_SECONDS = 15   # كل كم ثانية نعيد محاولة أخذ قفل مشغول

# القفل الفعّال لهذي العملية — يقرأه أمر /health لعرض حالة النسخة.
current: "InstanceLock | None" = None


class InstanceLock:
    """قفل النسخة الواحدة. الاستخدام: acquire() ثم start_heartbeat() ثم release()."""

    def __init__(self) -> None:
        global current

        self.instance_id = uuid.uuid4().hex[:12]
        self.hostname = f"{socket.gethostname()}/{os.getpid()}"
        self.enabled = True
        self.held = False
        self._task: asyncio.Task | None = None
        current = self

    def _now(self) -> datetime:
        return datetime.now(settings.tz)

    async def _try_take(self) -> bool:
        """محاولة واحدة لأخذ القفل. يرجع True لو صار لنا."""
        row = await db.get_bot_lock()
        if row is None:
            # الصف مفقود (جدول موجود لكن بدون صف) — ننشئه ونأخذ القفل مباشرة.
            await db.create_bot_lock_row(self.instance_id, self.hostname, self._now())
            return True

        holder = row.get("instance_id")
        if holder == self.instance_id:
            return True

        heartbeat = row.get("heartbeat_at")
        if holder and heartbeat:
            age = self._now() - datetime.fromisoformat(heartbeat)
            if age < timedelta(seconds=LEASE_SECONDS):
                logger.warning(
                    "نسخة ثانية من البوت شغّالة (instance=%s host=%s، آخر نبضة قبل %ds) — ننتظر.",
                    holder, row.get("hostname"), int(age.total_seconds()),
                )
                return False
            logger.warning("قفل النسخة السابقة (%s) ميّت منذ %ds — نتسلّمه.", holder, int(age.total_seconds()))

        return await db.take_bot_lock(self.instance_id, self.hostname, holder, self._now())

    async def acquire(self, wait: bool = True) -> bool:
        """يأخذ القفل، وينتظر بصبر لو نسخة أخرى حيّة تمسكه.

        يرجع True لو صار القفل لنا (أو تعطّل القفل نفسه فأكملنا بدونه).
        """
        while True:
            try:
                if await self._try_take():
                    self.held = True
                    logger.info("قفل النسخة الواحدة: تم (instance=%s host=%s)", self.instance_id, self.hostname)
                    return True
            except db.DbError:
                logger.warning("تعذّر استخدام جدول bot_lock — نكمل بدون قفل النسخة الواحدة.")
                self.enabled = False
                return True

            if not wait:
                return False
            await asyncio.sleep(WAIT_RETRY_SECONDS)

    def start_heartbeat(self, on_lost) -> None:
        """يبدأ تجديد النبضة بالخلفية. on_lost تُستدعى لو ضاع القفل لنسخة ثانية."""
        if not self.enabled or not self.held:
            return

        async def _run() -> None:
            while True:
                await asyncio.sleep(HEARTBEAT_SECONDS)
                try:
                    if not await db.heartbeat_bot_lock(self.instance_id, self._now()):
                        logger.error("ضاع قفل النسخة الواحدة — نسخة ثانية تسلّمت. إيقاف هذي النسخة.")
                        self.held = False
                        on_lost()
                        return
                except db.DbError:
                    # فشل عابر بقاعدة البيانات: ما نوقف البوت، المهلة تكفي لمحاولتين.
                    logger.warning("فشل تجديد نبضة القفل — نعيد المحاولة بعد %ds", HEARTBEAT_SECONDS)

        self._task = asyncio.create_task(_run())

    async def release(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if not (self.enabled and self.held):
            return
        try:
            await db.release_bot_lock(self.instance_id)
            logger.info("تم تحرير قفل النسخة الواحدة")
        except db.DbError:
            logger.warning("تعذّر تحرير القفل — بينتهي تلقائياً بعد %ds", LEASE_SECONDS)
        finally:
            self.held = False

"""تحميل إعدادات التشغيل من متغيرات البيئة (.env) والتحقق منها عند الإقلاع."""

import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

_REQUIRED = (
    "BOT_TOKEN", "SUPABASE_URL", "SUPABASE_KEY", "MY_CHAT_ID",
    "GROQ_API_KEY", "GEMINI_API_KEY",
)


@dataclass(frozen=True)
class Settings:
    bot_token: str
    supabase_url: str
    supabase_key: str
    my_chat_id: int
    timezone_name: str
    groq_api_key: str
    gemini_api_key: str
    google_client_id: str | None
    google_client_secret: str | None
    google_calendar_id: str

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone_name)

    @property
    def google_app_configured(self) -> bool:
        """هل بيانات تطبيق Google (client_id/secret) موجودة؟ لا يعني هذا وحده أن
        الحساب مربوط فعلياً — ذلك يعتمد على وجود refresh_token في settings (core/db.py)،
        يُفحص وقت التشغيل عبر core.calendar لأنه مخزّن بقاعدة البيانات لا في env."""
        return bool(self.google_client_id and self.google_client_secret)


def _load() -> Settings:
    missing = [name for name in _REQUIRED if not os.getenv(name)]
    if missing:
        raise RuntimeError(
            f"متغيرات بيئة ناقصة: {', '.join(missing)} — انسخ .env.example إلى .env وعبّئها."
        )

    raw_chat_id = os.environ["MY_CHAT_ID"]
    try:
        my_chat_id = int(raw_chat_id)
    except ValueError:
        raise RuntimeError(f"MY_CHAT_ID لازم يكون رقم، القيمة الحالية: {raw_chat_id!r}") from None

    return Settings(
        bot_token=os.environ["BOT_TOKEN"],
        supabase_url=os.environ["SUPABASE_URL"].rstrip("/"),
        supabase_key=os.environ["SUPABASE_KEY"],
        my_chat_id=my_chat_id,
        timezone_name=os.getenv("TIMEZONE", "Asia/Riyadh"),
        groq_api_key=os.environ["GROQ_API_KEY"],
        gemini_api_key=os.environ["GEMINI_API_KEY"],
        google_client_id=os.getenv("GOOGLE_CLIENT_ID") or None,
        google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET") or None,
        google_calendar_id=os.getenv("GOOGLE_CALENDAR_ID") or "primary",
    )


settings = _load()

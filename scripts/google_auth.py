"""مصادقة OAuth مرة واحدة مع Google Calendar — يُشغَّل محلياً فقط (يفتح متصفح).

يحتاج GOOGLE_CLIENT_ID و GOOGLE_CLIENT_SECRET في .env (من Google Cloud Console
→ Credentials → Create Credentials → OAuth client ID → نوع Desktop app).
بعد ما توافق في المتصفح، يطبع GOOGLE_REFRESH_TOKEN — حطه في .env محلياً
وفي متغيرات البيئة على Railway، والبوت يستخدمه على الخادم بلا أي تدخل لاحق.

الاستخدام (من جذر المشروع):
    python -m scripts.google_auth
"""

import logging
import os

from dotenv import load_dotenv
from google_auth_oauthlib.flow import InstalledAppFlow

logger = logging.getLogger("google_auth")

SCOPES = ["https://www.googleapis.com/auth/calendar"]


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    load_dotenv()

    client_id = os.getenv("GOOGLE_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
    if not client_id or not client_secret:
        logger.error(
            "عبّي GOOGLE_CLIENT_ID و GOOGLE_CLIENT_SECRET في .env أول "
            "(Google Cloud Console → OAuth client من نوع Desktop app)."
        )
        return

    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }

    flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
    creds = flow.run_local_server(port=0)

    if not creds.refresh_token:
        logger.error(
            "ما رجع Google رِفريش توكن (يصير لو سبق ووافقت على نفس التطبيق). "
            "روح https://myaccount.google.com/permissions واسحب صلاحية التطبيق، ثم أعد المحاولة."
        )
        return

    logger.info("تم! أضف السطر التالي إلى .env محلياً وإلى متغيرات البيئة على Railway:")
    print(f"\nGOOGLE_REFRESH_TOKEN={creds.refresh_token}\n")


if __name__ == "__main__":
    main()

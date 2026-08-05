"""اختبار رسالة الخطأ للمستخدم (bot/handlers._error_message).

العطل اللي تعالجه: كل شيء كان يرد "صار عندي خطأ تقني" — سواء السبب جداول ناقصة
بقاعدة البيانات (يحتاج تشغيل ملف ترقية) أو حصة LLM منتهية (يحتاج انتظار) أو عطل
عابر. الرسالة الغامضة خلّت تشخيص المشكلة ياخذ وقتاً طويلاً.
"""

import pytest

from bot import handlers, texts
from core import db, llm


@pytest.fixture(autouse=True)
def _clear_schema_problems():
    db.schema_problems.clear()
    yield
    db.schema_problems.clear()


def test_db_error_with_known_schema_problems_explains_the_fix():
    db.schema_problems.extend(["goals: Could not find the table", "progress: column sent_at does not exist"])

    message = handlers._error_message(db.DbError("list_goals"))

    assert "migrations/003_repair.sql" in message
    assert "goals" in message and "progress" in message


def test_db_error_without_schema_problems_keeps_technical_hint():
    message = handlers._error_message(db.DbError("get_settings_row"))

    assert message.startswith(texts.GENERIC_ERROR.split("\n")[0][:10])
    assert "get_settings_row" in message


def test_quota_error_says_quota_not_technical_failure():
    assert handlers._error_message(llm.LlmQuotaError("all providers")) == texts.LLM_QUOTA_ERROR


def test_unknown_error_still_names_its_type():
    message = handlers._error_message(ValueError("boom"))

    assert "ValueError" in message

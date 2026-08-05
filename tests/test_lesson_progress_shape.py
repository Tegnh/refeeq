"""اختبار تطبيع شكل progress المضمّن (core/db.lesson_progress).

العطل الحقيقي: PostgREST يرجّع العلاقة المضمّنة **ككائن** لا كقائمة، لأن
progress.lesson_id فريد فيعتبرها واحد-لواحد. الكود كان يفترض قائمة (prog[0])
فانفجر بـ KeyError: 0 على أول بيانات حقيقية — وظهر للمستخدم كـ"خطأ تقني"
في /health و /today و /stats.

الاختبار يثبّت الشكلين معاً عشان ما يرجع العطل لو تغيّر سلوك PostgREST مرة ثانية.
"""

import pytest

from core import db

OBJECT_SHAPE = {"id": 1, "title": "درس", "progress": {"status": "done", "started_at": "2026-08-05T10:00:00+03:00"}}
LIST_SHAPE = {"id": 2, "title": "درس", "progress": [{"status": "started", "started_at": "2026-08-05T11:00:00+03:00"}]}
EMPTY_LIST = {"id": 3, "title": "درس", "progress": []}
NULL_SHAPE = {"id": 4, "title": "درس", "progress": None}
MISSING = {"id": 5, "title": "درس"}


@pytest.mark.parametrize(
    ("lesson", "expected"),
    [
        (OBJECT_SHAPE, "done"),      # الشكل الفعلي من Supabase
        (LIST_SHAPE, "started"),     # الشكل القديم المفترض
        (EMPTY_LIST, "pending"),
        (NULL_SHAPE, "pending"),
        (MISSING, "pending"),
    ],
)
def test_lesson_status_handles_every_shape(lesson, expected):
    assert db.lesson_status(lesson) == expected


def test_lesson_progress_returns_row_or_none():
    assert db.lesson_progress(OBJECT_SHAPE)["status"] == "done"
    assert db.lesson_progress(LIST_SHAPE)["status"] == "started"
    assert db.lesson_progress(EMPTY_LIST) is None
    assert db.lesson_progress(NULL_SHAPE) is None
    assert db.lesson_progress(MISSING) is None

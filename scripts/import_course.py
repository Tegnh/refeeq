"""استيراد كورس من ملف CSV إلى جدولي courses و lessons مع تهيئة progress.

الاستخدام (من جذر المشروع):
    python -m scripts.import_course data/courses/excel_basics.csv --name "أساسيات إكسل"

إعادة تشغيل السكربت على نفس الملف آمنة: الدروس تُحدَّث والتقدم المسجل لا يُمس.
"""

import argparse
import asyncio
import csv
import logging
import sys
from pathlib import Path

from core import db

logger = logging.getLogger("import_course")

REQUIRED_COLUMNS = {
    "lesson_no", "title", "url", "minutes", "concept", "check_question", "answer_key",
}


def read_rows(csv_path: Path) -> list[dict]:
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"أعمدة ناقصة في الملف: {', '.join(sorted(missing))}")
        rows = list(reader)
    if not rows:
        raise ValueError("ملف الكورس فاضي")
    return rows


async def run_import(csv_path: Path, course_name: str) -> None:
    rows = read_rows(csv_path)
    course = await db.upsert_course(course_name)
    logger.info("الكورس '%s' (id=%s)", course_name, course["id"])

    lessons_payload = [
        {
            "course_id": course["id"],
            "lesson_no": int(row["lesson_no"]),
            "title": row["title"].strip(),
            "url": row["url"].strip(),
            "minutes": int(row["minutes"]),
            "concept": row["concept"].strip(),
            "check_question": row["check_question"].strip(),
            "answer_key": row["answer_key"].strip(),
        }
        for row in rows
    ]
    await db.upsert_lessons(lessons_payload)

    lessons = await db.get_lessons_with_progress(course["id"])
    await db.init_progress([lesson["id"] for lesson in lessons])

    settings_row = await db.get_settings_row()
    if not settings_row.get("active_course_id"):
        await db.update_settings({"active_course_id": course["id"]})
        logger.info("تم تعيين '%s' ككورس نشط", course_name)

    logger.info("تم استيراد %d درس بنجاح", len(lessons_payload))


async def _main_async(csv_path: Path, course_name: str) -> None:
    try:
        await run_import(csv_path, course_name)
    finally:
        await db.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")

    parser = argparse.ArgumentParser(description="استيراد كورس من ملف CSV")
    parser.add_argument("csv_path", type=Path, help="مسار ملف CSV داخل data/courses/")
    parser.add_argument("--name", help="اسم الكورس (الافتراضي: مشتق من اسم الملف)")
    args = parser.parse_args()

    if not args.csv_path.exists():
        logger.error("الملف غير موجود: %s", args.csv_path)
        sys.exit(1)

    course_name = args.name or args.csv_path.stem.replace("_", " ").title()
    try:
        asyncio.run(_main_async(args.csv_path, course_name))
    except Exception as exc:
        logger.error("فشل الاستيراد: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()

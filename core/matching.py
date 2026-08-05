"""مطابقة الأسماء اللي يذكرها المستخدم بالكلام الحر (أسماء الكورسات حالياً).

المطابقة الحرفية (ilike '%الاسم%') كانت تفشل على حالات بسيطة جداً بمحادثات حقيقية:
المستخدم كتب "Git and GitHub" والكورس المخزّن اسمه "GitHub و Git" — نفس الكلمتين،
بس الترتيب مختلف وكلمة الوصل مختلفة، فما فيه أي تطابق نصي والبوت يرد "ما لقيت كورس
بهذا الاسم" رغم أن الكورس قدّامه.

الحل هنا: نطبّع الاسم (حروف صغيرة، بلا تشكيل، بلا رموز، مسافة واحدة، توحيد
الألف/الياء/التاء المربوطة)، نتجاهل كلمات الوصل، ونجرّب أربع مراحل مرتّبة من الأدق
للأوسع. أول مرحلة ترجع نتيجة هي الجواب — عشان تطابق دقيق واحد ما يضيع وسط نتائج
تقريبية فتصير المطابقة "غامضة" بلا سبب.
"""

import difflib
import re

# كلمات وصل/حشو ما تميّز اسماً عن اسم — وجودها أو غيابها ما يفرّق بالمطابقة.
CONNECTOR_WORDS = frozenset({
    "and", "the", "of", "in", "on", "for", "with", "a", "an",
    "و", "مع", "في", "ال", "علي", "كورس", "دوره", "course",
})
FUZZY_CUTOFF = 0.72
FUZZY_LIMIT = 3

_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۜـ]")
_NON_WORD = re.compile(r"[^0-9a-zء-ي]+")
_ALEF = re.compile(r"[آأإٱ]")  # آ أ إ ٱ → ا


def normalize(value: str) -> str:
    """نص مطبّع للمقارنة: حروف صغيرة، بلا تشكيل ولا رموز، ومسافة مفردة."""
    text = (value or "").strip().lower()
    text = _DIACRITICS.sub("", text)
    text = _ALEF.sub("ا", text)
    text = text.replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    text = _NON_WORD.sub(" ", text)
    return " ".join(text.split())


def tokens(value: str) -> frozenset[str]:
    """كلمات الاسم المميِّزة (بعد التطبيع وحذف كلمات الوصل)."""
    return frozenset(normalize(value).split()) - CONNECTOR_WORDS


def match_courses(query: str, courses: list[dict], key: str = "name") -> list[dict]:
    """يرجع الكورسات اللي تطابق الاسم المذكور — فاضية لو ما فيه، وأكثر من واحد
    لو الاسم غامض فعلاً (المستدعي يسأل المستخدم وقتها بدل ما يخمّن)."""
    query_norm = normalize(query)
    if not query_norm:
        return []

    entries = [(course, normalize(course.get(key) or ""), tokens(course.get(key) or "")) for course in courses]
    query_tokens = tokens(query)

    exact = [course for course, norm, _ in entries if norm == query_norm]
    if exact:
        return exact

    # نفس الكلمات بترتيب مختلف، أو أحدهما مجموعة جزئية من الآخر:
    # "Git and GitHub" ≡ "GitHub و Git".
    if query_tokens:
        by_tokens = [
            course for course, _, course_tokens in entries
            if course_tokens and (course_tokens <= query_tokens or query_tokens <= course_tokens)
        ]
        if by_tokens:
            return by_tokens

    contained = [
        course for course, norm, _ in entries
        if norm and (norm in query_norm or query_norm in norm)
    ]
    if contained:
        return contained

    close = set(difflib.get_close_matches(
        query_norm, [norm for _, norm, _ in entries], n=FUZZY_LIMIT, cutoff=FUZZY_CUTOFF,
    ))
    return [course for course, norm, _ in entries if norm in close]

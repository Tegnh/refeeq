"""واجهة LLM موحّدة: Groq أولاً، وعند أي فشل تحويل تلقائي إلى Gemini.

بقية الكود يستدعي chat()/grade() فقط ولا يعرف أي مزود اشتغل فعلياً.
verify_image() حالة خاصة: تستدعي Gemini Vision مباشرة بدون تحويل،
لأن Groq في هذا الإعداد نصّي فقط.
"""

import base64
import json
import logging

import httpx

from core.settings import settings

logger = logging.getLogger(__name__)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "llama-3.3-70b-versatile"

GEMINI_MODEL = "gemini-2.0-flash"
GEMINI_URL = (
    f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
)

_TIMEOUT = 20.0


class LlmError(Exception):
    """فشل كل مزودي LLM المتاحين لهذا الاستدعاء."""


def _parse_json_content(raw: str, provider: str) -> dict:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.error("رد %s ليس JSON صالح: %r", provider, raw[:300])
        raise LlmError(f"invalid JSON from {provider}") from exc


async def _call_groq(system: str, user: str) -> dict:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await client.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {settings.groq_api_key}"},
            json={
                "model": GROQ_MODEL,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.2,
            },
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return _parse_json_content(content, "Groq")


async def _call_gemini(system: str, user: str) -> dict:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await client.post(
            GEMINI_URL,
            params={"key": settings.gemini_api_key},
            json={
                "system_instruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"response_mime_type": "application/json"},
            },
        )
        resp.raise_for_status()
        content = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        return _parse_json_content(content, "Gemini")


async def chat(system: str, user: str) -> dict:
    """يرجع dict مفكوك من JSON. يجرب Groq، وعند أي فشل يحوّل لـ Gemini."""
    try:
        return await _call_groq(system, user)
    except Exception as exc:
        logger.warning("فشل Groq (%s)، التحويل إلى Gemini", exc)

    try:
        return await _call_gemini(system, user)
    except Exception as exc:
        logger.error("فشل Gemini أيضاً: %s", exc)
        raise LlmError("both Groq and Gemini failed") from exc


GRADE_SYSTEM = (
    "أنت مساعد يصحح إجابة طالب على سؤال تحقق فهم بعد درس قصير. "
    "قارن إجابة الطالب مع الفكرة الأساسية في الإجابة النموذجية، بدون تشدد حرفي بالكلمات — "
    "المهم أنه فاهم الفكرة. أرجع JSON فقط بهذا الشكل بالضبط: "
    '{"is_correct": true|false, "feedback": "جملة أو جملتين بالعربي، بنبرة صديق مباشر لا متحمّس"}'
)


async def grade(question: str, answer_key: str, student: str) -> dict:
    """تصحيح إجابة نصية على سؤال تحقق. يرجع {"is_correct": bool, "feedback": str}."""
    user = (
        f"السؤال: {question}\n"
        f"الإجابة النموذجية: {answer_key}\n"
        f"إجابة الطالب: {student}"
    )
    return await chat(GRADE_SYSTEM, user)


async def _call_gemini_vision(prompt: str, image_bytes: bytes, mime_type: str) -> dict:
    b64 = base64.b64encode(image_bytes).decode("ascii")
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(
                GEMINI_URL,
                params={"key": settings.gemini_api_key},
                json={
                    "contents": [{
                        "role": "user",
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": mime_type, "data": b64}},
                        ],
                    }],
                    "generationConfig": {"response_mime_type": "application/json"},
                },
            )
            resp.raise_for_status()
            content = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
            return _parse_json_content(content, "Gemini Vision")
    except LlmError:
        raise
    except Exception as exc:
        logger.error("فشل Gemini Vision: %s", exc)
        raise LlmError("Gemini Vision failed") from exc


async def verify_image(image_bytes: bytes, mime_type: str, title: str, concept: str) -> dict:
    """تحقق من صورة تطبيق عملي عبر Gemini Vision مباشرة (بدون fallback نصي)."""
    prompt = (
        f"هذا تطبيق الطالب لدرس {title}. "
        f"تحقق هل ينفّذ الفكرة التالية بشكل صحيح: {concept}. "
        'أرجع JSON فقط بهذا الشكل بالضبط: '
        '{"verified": true|false, "feedback": "جملة أو جملتين بالعربي، بنبرة صديق مباشر"}'
    )
    return await _call_gemini_vision(prompt, image_bytes, mime_type)


VISION_EXTRACT_PROMPT = (
    "استخرج كل النص والمحتوى التعليمي من هذه الصورة (قد تكون صفحة ممسوحة ضوئياً)، "
    "بدون تلخيص أو حذف، وحافظ على الترتيب المنطقي. "
    'أرجع JSON فقط بهذا الشكل بالضبط: {"text": "..."}'
)


async def vision_extract_text(image_bytes: bytes, mime_type: str) -> str:
    """يستخرج كل النص/المحتوى من صورة عبر Gemini Vision. يُستخدم لصور الدروس وPDF الممسوح ضوئياً."""
    result = await _call_gemini_vision(VISION_EXTRACT_PROMPT, image_bytes, mime_type)
    return (result.get("text") or "").strip()

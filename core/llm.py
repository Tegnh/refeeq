"""واجهة LLM موحّدة: Groq أولاً (بموديل احتياطي)، وعند أي فشل تحويل إلى Gemini.

بقية الكود يستدعي chat()/grade() فقط ولا يعرف أي مزود اشتغل فعلياً.
verify_image()/vision_extract_text() حالة خاصة: Gemini Vision مباشرة بدون تحويل،
لأن مزود النص (Groq) في هذا الإعداد نصّي فقط.

سياسة الفشل (مبنية على أعطال حقيقية صارت بالتشغيل):
- 429/5xx = خطأ عابر أو حصة منتهية → إعادة محاولة مع مهلة تصاعدية، ثم المزوّد التالي.
- لو كل المزودات فشلت بسبب الحصة تحديداً نرفع LlmQuotaError عشان الرسالة للمستخدم
  تقول "حصة الذكاء الاصطناعي خلصت" بدل "خطأ تقني" غامض — الفرق مهم لأن الأول
  ينحل بالانتظار/ترقية المفتاح والثاني يوحي بعطل بالبوت.
"""

import asyncio
import base64
import json
import logging

import httpx

from core.settings import settings

logger = logging.getLogger(__name__)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS = ("llama-3.3-70b-versatile", "openai/gpt-oss-120b", "llama-3.1-8b-instant")

GEMINI_MODEL = "gemini-2.0-flash"
GEMINI_URL = (
    f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
)

_TIMEOUT = 30.0
_VISION_TIMEOUT = 90.0  # صور/صفحات ممسوحة ضوئياً تاخذ وقتاً أطول من النص
# 429 مستثنى عمداً: ما ننتظر حصة موديل مزحوم والمستخدم واقف ينتظر رد — ننتقل
# فوراً للموديل/المزوّد التالي (حدود Groq لكل موديل على حدة).
_RETRY_STATUSES = frozenset({408, 500, 502, 503, 504})
_MAX_ATTEMPTS = 2
_BACKOFF_SECONDS = (1.5,)
_MAX_RETRY_AFTER_SECONDS = 5


class LlmError(Exception):
    """فشل كل مزودي LLM المتاحين لهذا الاستدعاء."""


class LlmQuotaError(LlmError):
    """كل المزودين رفضوا بسبب الحصة/الحد اليومي (429) — ينحل بالانتظار أو ترقية المفتاح."""


def _parse_json_content(raw: str, provider: str) -> dict:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.error("رد %s ليس JSON صالح: %r", provider, raw[:300])
        raise LlmError(f"invalid JSON from {provider}") from exc


def _retry_delay(resp: httpx.Response, attempt: int) -> float:
    """مهلة إعادة المحاولة: نحترم Retry-After لو أرسله المزوّد (بسقف)، وإلا تصاعدي."""
    header = resp.headers.get("retry-after")
    if header:
        try:
            return min(float(header), _MAX_RETRY_AFTER_SECONDS)
        except ValueError:
            pass
    return _BACKOFF_SECONDS[min(attempt - 1, len(_BACKOFF_SECONDS) - 1)]


async def _post_with_retry(
    client: httpx.AsyncClient, provider: str, url: str, **kwargs
) -> httpx.Response:
    """POST مع إعادة محاولة للأخطاء العابرة. يرفع LlmQuotaError لو الرفض حصة (429)."""
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        resp = await client.post(url, **kwargs)
        if resp.status_code < 400:
            return resp

        if resp.status_code == 429:
            logger.warning("%s رجّع 429 (حصة/ازدحام): %s", provider, resp.text[:200])
            raise LlmQuotaError(f"{provider} quota/rate limit")

        if resp.status_code not in _RETRY_STATUSES or attempt == _MAX_ATTEMPTS:
            break

        delay = _retry_delay(resp, attempt)
        logger.warning(
            "%s رجّع %s (محاولة %d/%d) — إعادة بعد %.1fs",
            provider, resp.status_code, attempt, _MAX_ATTEMPTS, delay,
        )
        await asyncio.sleep(delay)

    logger.error("فشل %s نهائياً: status=%s body=%s", provider, resp.status_code, resp.text[:300])
    raise LlmError(f"{provider} failed with status {resp.status_code}")


async def _call_groq(system: str, user: str, model: str) -> dict:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await _post_with_retry(
            client, f"Groq[{model}]", GROQ_URL,
            headers={"Authorization": f"Bearer {settings.groq_api_key}"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.2,
            },
        )
        content = resp.json()["choices"][0]["message"]["content"]
        return _parse_json_content(content, f"Groq[{model}]")


async def _call_gemini(system: str, user: str) -> dict:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await _post_with_retry(
            client, "Gemini", GEMINI_URL,
            headers={"x-goog-api-key": settings.gemini_api_key},
            json={
                "system_instruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"response_mime_type": "application/json"},
            },
        )
        content = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        return _parse_json_content(content, "Gemini")


async def chat(system: str, user: str) -> dict:
    """يرجع dict مفكوك من JSON. يجرب موديلات Groq بالترتيب ثم Gemini.

    يرفع LlmQuotaError لو كل الفشل كان بسبب الحصة، وإلا LlmError.
    """
    all_quota = True
    for model in GROQ_MODELS:
        try:
            return await _call_groq(system, user, model)
        except LlmQuotaError:
            logger.warning("حصة Groq منتهية على الموديل %s — نجرب التالي", model)
        except Exception as exc:
            all_quota = False
            logger.warning("فشل Groq[%s] (%s) — نجرب التالي", model, exc)

    try:
        return await _call_gemini(system, user)
    except LlmQuotaError as exc:
        logger.error("حصة Gemini منتهية أيضاً — كل المزودين رفضوا بسبب الحصة")
        if all_quota:
            raise
        raise LlmError("all providers failed") from exc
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
        async with httpx.AsyncClient(timeout=_VISION_TIMEOUT) as client:
            resp = await _post_with_retry(
                client, "Gemini Vision", GEMINI_URL,
                headers={"x-goog-api-key": settings.gemini_api_key},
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


async def probe_providers() -> dict[str, str]:
    """فحص سريع لحالة المزودين (يستخدمه أمر /health) — يرجع {اسم المزود: الحالة}."""
    status: dict[str, str] = {}

    try:
        await _call_groq("Reply with JSON only.", 'Return {"ok": 1}', GROQ_MODELS[0])
        status["Groq"] = "شغّال ✅"
    except LlmQuotaError:
        status["Groq"] = "الحصة منتهية ⚠️"
    except Exception as exc:
        status["Groq"] = f"معطّل ❌ ({type(exc).__name__})"

    try:
        await _call_gemini("Reply with JSON only.", 'Return {"ok": 1}')
        status["Gemini"] = "شغّال ✅"
    except LlmQuotaError:
        status["Gemini"] = "الحصة منتهية ⚠️"
    except Exception as exc:
        status["Gemini"] = f"معطّل ❌ ({type(exc).__name__})"

    return status

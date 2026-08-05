"""اختبارات سلسلة مزودي LLM (core/llm.py).

الخلفية: بالتشغيل الحقيقي انتهت حصة Gemini (429) وصار كل شيء يرد "خطأ تقني"
بلا تمييز. المطلوب: ننتقل للموديل/المزوّد التالي فوراً عند 429، وإذا رفض
الجميع بسبب الحصة نرفع LlmQuotaError عشان رسالة المستخدم تقول السبب الصح.
"""

import httpx
import pytest

from core import llm

GROQ_HOST = "api.groq.com"


def _response(status: int, payload: dict, url: str) -> httpx.Response:
    return httpx.Response(status, json=payload, request=httpx.Request("POST", url))


def _groq_ok(url: str) -> httpx.Response:
    return _response(200, {"choices": [{"message": {"content": '{"action": "ok"}'}}]}, url)


def _gemini_ok(url: str) -> httpx.Response:
    return _response(200, {"candidates": [{"content": {"parts": [{"text": '{"action": "gemini"}'}]}}]}, url)


@pytest.fixture
def calls(monkeypatch):
    """يسجّل كل نداء POST ويسمح للاختبار يحدد رد كل مزوّد."""
    recorded: list[str] = []

    def install(handler):
        async def fake_post(self, url, **kwargs):
            model = (kwargs.get("json") or {}).get("model", "gemini")
            recorded.append(model)
            return handler(str(url), model)

        monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
        return recorded

    return install


async def test_first_model_success_skips_the_rest(calls):
    recorded = calls(lambda url, model: _groq_ok(url))

    result = await llm.chat("system", "user")

    assert result == {"action": "ok"}
    assert recorded == [llm.GROQ_MODELS[0]]


async def test_rate_limited_model_falls_through_to_next(calls):
    def handler(url, model):
        if model == llm.GROQ_MODELS[0]:
            return _response(429, {"error": "rate limit"}, url)
        return _groq_ok(url)

    recorded = calls(handler)
    result = await llm.chat("system", "user")

    assert result == {"action": "ok"}
    assert recorded == [llm.GROQ_MODELS[0], llm.GROQ_MODELS[1]]


async def test_all_groq_models_down_falls_back_to_gemini(calls):
    def handler(url, model):
        if GROQ_HOST in url:
            return _response(500, {"error": "boom"}, url)
        return _gemini_ok(url)

    recorded = calls(handler)
    result = await llm.chat("system", "user")

    assert result == {"action": "gemini"}
    assert recorded[-1] == "gemini"


async def test_quota_everywhere_raises_quota_error(calls):
    calls(lambda url, model: _response(429, {"error": "quota exceeded"}, url))

    with pytest.raises(llm.LlmQuotaError):
        await llm.chat("system", "user")


async def test_mixed_failures_raise_plain_llm_error(calls):
    """فشل غير حصصي في مكان ما → LlmError عادي (رسالة "خطأ تقني" هي الصح هنا)."""
    def handler(url, model):
        if GROQ_HOST in url:
            return _response(503, {"error": "unavailable"}, url)
        return _response(429, {"error": "quota"}, url)

    calls(handler)

    with pytest.raises(llm.LlmError) as excinfo:
        await llm.chat("system", "user")
    assert not isinstance(excinfo.value, llm.LlmQuotaError)

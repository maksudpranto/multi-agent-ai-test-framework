"""Provider adapters: the OpenAI-compatible token ceiling and Gemini retries.

A small call (the 1024-token input extractor) must not cap later calls for the
same model: reasoning models such as GPT-OSS spend the budget thinking and then
return no answer. Only a 413 rejection may lower the ceiling. Gemini must wait
out timeouts and overload so one bad minute does not fail an experiment cell.
"""
import httpx

from app.llm import openai_compatible as oc
from app.llm.base import LLMMessage


class _Resp:
    def __init__(self, status: int):
        self.status_code = status
        self.headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("err", request=None, response=None)

    def json(self):
        return {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}


def _provider():
    return oc.OpenAICompatibleProvider(base_url="https://example.test/v1", api_key="k")


def _call(provider, max_tokens):
    provider.complete(
        messages=[LLMMessage(role="user", content="hi")],
        model="test-model", max_tokens=max_tokens,
    )


def test_small_call_does_not_cap_later_calls(monkeypatch):
    oc._MODEL_TOKEN_CEILING.clear()
    sent: list[int] = []

    def post(url, json, **kw):
        sent.append(json["max_tokens"])
        return _Resp(200)

    monkeypatch.setattr(oc.httpx, "post", post)
    p = _provider()
    _call(p, 1024)
    _call(p, 8192)
    assert sent == [1024, 8192]


def test_413_lowers_the_ceiling_for_later_calls(monkeypatch):
    oc._MODEL_TOKEN_CEILING.clear()
    sent: list[int] = []

    def post(url, json, **kw):
        sent.append(json["max_tokens"])
        return _Resp(413 if json["max_tokens"] > 4096 else 200)

    monkeypatch.setattr(oc.httpx, "post", post)
    p = _provider()
    _call(p, 8192)  # 8192 rejected, 4096 accepted
    _call(p, 8192)  # starts at the learned 4096
    assert sent == [8192, 4096, 4096]
    oc._MODEL_TOKEN_CEILING.clear()


def test_gemini_retries_timeouts_and_overload(monkeypatch):
    """A read timeout and a 503 are waited out; the third attempt succeeds."""
    from app.llm import gemini_provider as gp

    class _GResp(_Resp):
        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}

    calls = []

    def post(url, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ReadTimeout("slow")
        return _GResp(503 if len(calls) == 2 else 200)

    monkeypatch.setattr(gp.httpx, "post", post)
    monkeypatch.setattr(gp.time, "sleep", lambda s: None)
    out = gp.GeminiProvider(api_key="k").complete(
        messages=[LLMMessage(role="user", content="hi")], model="m",
    )
    assert out.text == "{}"
    assert len(calls) == 3

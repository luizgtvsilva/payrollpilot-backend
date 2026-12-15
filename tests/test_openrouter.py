import functools
import json

import httpx2
import openai
import pytest

from payrollpilot import openrouter

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}
MESSAGES = [{"role": "user", "content": "Answer ok=true."}]
COMPLETION = {
    "id": "gen-1", "object": "chat.completion", "created": 0, "model": "anthropic/claude-haiku-5.5-20261007",
    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": '{"ok": true}'}}],
}


def openrouter_answering(monkeypatch, status: int, body: dict) -> list[httpx2.Request]:
    """Routes the SDK to a fake OpenRouter; returns the list of requests it receives."""
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(status, json=body)

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    monkeypatch.setattr(openrouter, "OpenAI", functools.partial(openai.OpenAI, http_client=client))
    return seen


def test_request_sends_the_schema_and_requires_the_parameters(monkeypatch):
    seen = openrouter_answering(monkeypatch, 200, COMPLETION)
    reply = openrouter.complete_json("anthropic/claude-haiku-5.5", MESSAGES, SCHEMA)
    assert reply == openrouter.ModelReply(model="anthropic/claude-haiku-5.5-20261007", text='{"ok": true}')
    assert str(seen[0].url) == "https://openrouter.ai/api/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer test-key"
    body = json.loads(seen[0].content)
    assert body["response_format"] == {
        "type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": SCHEMA},
    }
    assert body["provider"] == {"require_parameters": True}
    assert body["max_tokens"] == 4096
    assert "temperature" not in body


def test_server_error_is_retried_once_then_raised(monkeypatch):
    seen = openrouter_answering(monkeypatch, 503, {"error": {"message": "unavailable"}})
    with pytest.raises(openai.APIStatusError):
        openrouter.complete_json("m", MESSAGES, SCHEMA)
    assert len(seen) == 2


@pytest.mark.parametrize("body", [{"error": {"message": "upstream", "code": 502}}, {**COMPLETION, "choices": []}])
def test_reply_without_a_choice_raises_an_sdk_error(monkeypatch, body):
    # The job stores an SDK error as a failed call (R8); any other exception leaves the round in `received`.
    openrouter_answering(monkeypatch, 200, body)
    with pytest.raises(openai.OpenAIError):
        openrouter.complete_json("m", MESSAGES, SCHEMA)


def test_reply_without_a_model_names_the_requested_model(monkeypatch):
    openrouter_answering(monkeypatch, 200, {**COMPLETION, "model": None})
    assert openrouter.complete_json("m", MESSAGES, SCHEMA).model == "m"


@pytest.mark.parametrize("key, model", [(None, "m"), ("", "m"), ("test-key", "")])
def test_missing_key_or_model_sends_nothing(monkeypatch, key, model):
    # Without the guard, the SDK falls back to OPENAI_API_KEY and sends that key to OpenRouter.
    seen = openrouter_answering(monkeypatch, 200, COMPLETION)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-another-provider")
    if key is None:
        monkeypatch.delenv("OPENROUTER_API_KEY")
    else:
        monkeypatch.setenv("OPENROUTER_API_KEY", key)
    with pytest.raises(openai.OpenAIError):
        openrouter.complete_json(model, MESSAGES, SCHEMA)
    assert seen == []


def test_missing_key_raises_an_sdk_error(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(openai.OpenAIError):
        openrouter.complete_json("m", MESSAGES, SCHEMA)


def test_reply_carries_the_usage(monkeypatch):
    usage = {"prompt_tokens": 812, "completion_tokens": 96, "total_tokens": 908, "cost": 0.00042}
    openrouter_answering(monkeypatch, 200, {**COMPLETION, "usage": usage})
    reply = openrouter.complete_json("anthropic/claude-haiku-5.5", MESSAGES, SCHEMA)
    assert (reply.input_tokens, reply.output_tokens, reply.cost) == (812, 96, 0.00042)

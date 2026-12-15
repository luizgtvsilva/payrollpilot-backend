"""The OpenRouter adapter of the model port (design 8). Synthetic data only (design 5.6)."""

import os
from dataclasses import dataclass

from openai import OpenAI, OpenAIError

BASE_URL = "https://openrouter.ai/api/v1"
MODEL_TIMEOUT = 30.0  # seconds; the SDK default is 10 minutes
MODEL_RETRIES = 1  # the SDK retries connection errors, 429 and 5xx; the default is 2
MAX_TOKENS = 4096


@dataclass(frozen=True)
class ModelReply:
    model: str  # the model ID that the reply names (stored with every call)
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost: float | None = None  # USD, as OpenRouter returns it


def complete_json(model: str, messages: list[dict[str, str]], schema: dict) -> ModelReply:
    """One chat call whose answer must follow `schema`. Raises `openai.OpenAIError` on every failure, also for a reply
    without a choice: the job stores it as a failed call (ruling R8)."""
    key = os.environ.get("OPENROUTER_API_KEY")
    # Checked here, so a missing key fails the call and not the worker's start. Without a key, the SDK reads
    # OPENAI_API_KEY and would send another provider's key to OpenRouter.
    if not key or not model:
        raise OpenAIError("the OpenRouter key or model is not set")
    client = OpenAI(base_url=BASE_URL, api_key=key, timeout=MODEL_TIMEOUT, max_retries=MODEL_RETRIES)
    response = client.chat.completions.create(
        model=model,
        messages=messages,
        response_format={"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}},
        max_tokens=MAX_TOKENS,
        # require_parameters refuses a route that would drop the schema. Send no parameter the model does not list
        # (for example temperature on the 5.5 models): the route would then be refused.
        extra_body={"provider": {"require_parameters": True}},
    )
    if not response.choices:  # an error body with status 200
        raise OpenAIError("the reply has no choice")
    usage = response.usage
    return ModelReply(
        response.model or model, response.choices[0].message.content,
        usage.prompt_tokens if usage else None, usage.completion_tokens if usage else None,
        getattr(usage, "cost", None),
    )

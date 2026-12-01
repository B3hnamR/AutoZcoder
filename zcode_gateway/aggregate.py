import json, time
from typing import Any
from .upstream import iter_sse_events

def aggregate_openai_stream(text: str, model: str, fallback_id: str) -> dict:
    """Collapse a captured SSE stream into a single chat.completion object."""
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    refusal_parts: list[str] = []
    tool_calls: dict[int, dict] = {}
    finish_reason: str | None = None
    completion_id = fallback_id
    created = int(time.time())
    usage: dict = {}
    upstream_error: str | None = None

    for event in iter_sse_events(text):
        if not isinstance(event, dict):
            continue
        # A later frame may carry "id": null / "created": null (a trailing
        # usage-only frame does); only a real value replaces the earlier one.
        if event.get("id"):
            completion_id = event["id"]
        if event.get("created") is not None:
            created = event["created"]
        if event.get("model"):
            model = event["model"]
        if event.get("usage"):
            usage = event["usage"]
        if event.get("error"):
            err = event["error"]
            upstream_error = (str(err.get("message") or err)
                              if isinstance(err, dict) else str(err))
        for choice in (event.get("choices") or []):
            delta = choice.get("delta") or {}
            if delta.get("content"):
                content_parts.append(delta["content"])
            # Reasoning models stream their thinking in a `reasoning` delta
            # (captured 2026-09-19, zcode-free/kimi-k3) and/or the OpenAI
            # `reasoning_content` delta. Collect BOTH so non-streaming
            # callers receive it instead of losing it, and emit both keys
            # so every dialect of consumer (OpenAI readers look for
            # reasoning_content, OpenRouter-style readers look for
            # reasoning) finds it.
            if delta.get("reasoning"):
                reasoning_parts.append(delta["reasoning"])
            elif delta.get("reasoning_content"):
                reasoning_parts.append(delta["reasoning_content"])
            # Providers signal a policy refusal with a `refusal` delta, not
            # `content`. Dropping it leaves the caller with an empty answer and
            # only a `content_filter` code, so they invent their own message.
            # It streams in fragments like content does, so collect them;
            # keeping only the last one truncates the refusal.
            if delta.get("refusal"):
                refusal_parts.append(delta["refusal"])
            for call in (delta.get("tool_calls") or []):
                # "index": null (some providers send it for a single call)
                # must not become a dict key: sorting None against int raises.
                try:
                    idx = 0 if call.get("index") is None else int(call["index"])
                except (TypeError, ValueError):
                    idx = 0
                slot = tool_calls.setdefault(idx, {
                    "id": "", "type": "function",
                    "function": {"name": "", "arguments": ""},
                })
                if call.get("id"):
                    slot["id"] = call["id"]
                fn = call.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] = fn["name"]
                args = fn.get("arguments")
                # A non-string fragment cannot be joined; ignore it rather
                # than crash the whole non-streaming response.
                if isinstance(args, str) and args:
                    slot["function"]["arguments"] += args
            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]

    message: dict[str, Any] = {"role": "assistant",
                               # '' not None when only reasoning streamed:
                               # None is only correct for tool-call-only
                               # messages, and clients doing
                               # msg["content"].strip() crash on it.
                               "content": "".join(content_parts)}
    if reasoning_parts:
        # OpenRouter-style additive field AND the OpenAI-style field: clients
        # that understand either key read it, everyone else ignores it.
        message["reasoning"] = "".join(reasoning_parts)
        message["reasoning_content"] = "".join(reasoning_parts)
    if tool_calls:
        message["tool_calls"] = [tool_calls[k] for k in sorted(tool_calls)]
        if not content_parts:
            # tool-call-only message: None is the OpenAI-correct value here
            message["content"] = None
        if finish_reason is None:
            # Clients that loop on finish_reason == "tool_calls" would
            # otherwise stop without running the tools.
            finish_reason = "tool_calls"
    refusal = "".join(refusal_parts) or None
    if refusal:
        # OpenAI's message object has a `refusal` field for exactly this
        message["refusal"] = refusal
        if finish_reason is None:
            finish_reason = "content_filter"
    # Only an otherwise empty answer is replaced by the error text: a
    # refusal or reasoning that streamed first is the real result.
    if upstream_error and not content_parts and not tool_calls \
            and not refusal_parts and not reasoning_parts:
        message["content"] = upstream_error

    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": created,
        "model": model,
        "choices": [{
            "index": 0,
            "message": message,
            "finish_reason": finish_reason or "stop",
        }],
        "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0,
                           "total_tokens": 0},
    }

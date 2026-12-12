"""Thin wrapper around an OpenAI-compatible chat-completions endpoint.

This is the replacement for the headless `claude -p` calls that previously
lived in rank.py and write.py. The contract is: give me a prompt and a JSON
Schema; get back a dict that conforms to the schema.

Provider is selected via env:
  LLM_BASE_URL        e.g. https://api.openai.com/v1, http://localhost:8000/v1
  LLM_API_KEY         bearer token (some local servers accept any non-empty value)
  LLM_EXTRA_HEADERS   optional JSON object of additional headers sent on every
                      request. Use for endpoints that require extra auth/routing
                      headers in addition to the bearer token. Example:
                        LLM_EXTRA_HEADERS='{"RITS_API_KEY": "xyz"}'
                        LLM_EXTRA_HEADERS='{"X-Tenant-Id": "abc"}'

Per-role settings (model id, per-call timeout, completion-token cap) are read
from the environment here and nowhere else: ``writer_config()`` for
WRITER_MODEL / WRITER_TIMEOUT_S / WRITER_MAX_TOKENS (write.py, new_edition.py)
and ``ranker_config()`` for the RANKER_* equivalents (rank.py). Callers pass
the resulting values to ``call_llm``. The model id is interpreted by the
target endpoint — there's no provider-side translation here.

Structured output defaults to `response_format={"type": "json_schema", strict:
true}`, which OpenAI and most compatible servers (vLLM, llama.cpp, LM Studio)
honor. Set LLM_RESPONSE_FORMAT=json_object (or none) for providers that reject
json_schema — e.g. LiteLLM-fronted Bedrock Claude, which 400s on the translated
output_config.format. We json.loads the message content regardless of mode; if
that fails, the caller sees a JSONDecodeError with the raw text logged.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any

from urllib.parse import urlparse

import openai
from openai import OpenAI

log = logging.getLogger("llm")

DEFAULT_TIMEOUT_S = 1200


@dataclass(frozen=True)
class RoleConfig:
    """Model id, per-call timeout and completion-token cap for one LLM role."""

    model: str
    timeout_s: int
    max_tokens: int


def writer_config() -> RoleConfig:
    """Settings for writer-class calls (write.py, new_edition.py), read from env now.

    Cap per-call output: healthy writer runs land around 6-8k completion
    tokens; 16k leaves headroom while failing fast on degenerate repetition
    loops (which we've seen burn 65k tokens producing unparseable JSON).
    """
    return RoleConfig(
        model=os.environ.get("WRITER_MODEL", "gpt-4o-mini"),
        timeout_s=int(os.environ.get("WRITER_TIMEOUT_S", "1200")),
        max_tokens=int(os.environ.get("WRITER_MAX_TOKENS", "16000")),
    )


def ranker_config() -> RoleConfig:
    """Settings for per-section ranker calls (rank.py), read from env now.

    The timeout is generous because per-call output is bounded by section
    size and papers (up to 100+) is the long pole. The healthy heaviest
    section lands around ~24k completion tokens; 32k fails fast on loops.
    """
    return RoleConfig(
        model=os.environ.get("RANKER_MODEL", "gpt-4o-mini"),
        timeout_s=int(os.environ.get("RANKER_TIMEOUT_S", "1800")),
        max_tokens=int(os.environ.get("RANKER_MAX_TOKENS", "32000")),
    )


class ContentFilterError(Exception):
    """The endpoint's content filter blocked the response.

    Deliberately not a RuntimeError: call_llm()'s retry loop catches
    RuntimeError, and re-sending an identical blocked prompt always fails the
    same way. Callers that can split the batch and drop the offending item
    should catch this instead.
    """


class LLMEndpointError(Exception):
    """The OpenAI SDK raised an APIStatusError or APIConnectionError.

    The cause is the host's credential, endpoint or model setting, which
    retrying or falling back cannot fix. Deliberately not a RuntimeError, so
    call_llm()'s retry loop and rank_section()'s unscored fallback let it
    through; the stage must fail rather than publish an unranked issue.
    The message never contains the API key or request headers.
    """


def _base_url_host() -> str:
    url = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
    return urlparse(url).hostname or "?"


def _extra_headers() -> dict[str, str]:
    raw = os.environ.get("LLM_EXTRA_HEADERS")
    if not raw:
        return {}
    try:
        extra = json.loads(raw)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"LLM_EXTRA_HEADERS is not valid JSON: {e}") from e
    if not isinstance(extra, dict):
        raise RuntimeError("LLM_EXTRA_HEADERS must be a JSON object")
    return {str(k): str(v) for k, v in extra.items()}


def _client() -> OpenAI:
    base_url = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
    api_key = os.environ.get("LLM_API_KEY")
    if not api_key:
        api_key = os.environ.get("OPENAI_API_KEY")
        if api_key:
            log.warning(
                "LLM_API_KEY is unset; falling back to OPENAI_API_KEY from the "
                "environment (base URL %s)", base_url,
            )
    if not api_key:
        raise RuntimeError("LLM_API_KEY (or OPENAI_API_KEY) is not set")
    return OpenAI(base_url=base_url, api_key=api_key)


def _append_usage(label: str, model: str, usage: Any) -> None:
    """Append one JSON line per API response to $LLM_USAGE_LOG, if set.

    run.sh points this at logs/usage-<date>.jsonl so publish.py and
    run_attempt.py can fill the runs and run_attempts token columns (#13).
    Each line carries $RUN_ATTEMPT so one attempt's spend can be told apart
    from the day's. Every response counts, including ones that fail to
    parse, since they were still billed. Never raises: usage accounting must
    not sink an otherwise-good call.
    """
    path = os.environ.get("LLM_USAGE_LOG")
    if not path:
        return
    def _int(name: str) -> int | None:
        v = getattr(usage, name, None)
        return v if isinstance(v, int) else None
    line = {
        "attempt": os.environ.get("RUN_ATTEMPT"),
        "label": label,
        "model": model,
        "prompt_tokens": _int("prompt_tokens"),
        "completion_tokens": _int("completion_tokens"),
    }
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except OSError as e:
        log.warning("could not append usage to %s: %s", path, e)


def usage_totals(path: str | None, attempt: str | None = None) -> dict | None:
    """Sum the per-call lines _append_usage() wrote to `path` (one JSON object each).

    Lives beside _append_usage() so the writer and reader of the usage-log
    format change together; publish.py and run_attempt.py both read it.

    With `attempt`, only that run attempt's lines count; without it, the
    whole day's (every attempt's spend went into the issue). Returns None
    when there is no usage log. A token total is None when no call reported
    it, so a missing count is never recorded as zero. `models` is
    "<label>:<model>" pairs, retries folded into their label.
    `tokens_by_model` is "<model>:<in>/<out>" pairs ("?" when unreported), so
    cost can be priced per model downstream.
    """
    if not path or not os.path.exists(path):
        return None
    calls = 0
    tokens = {"prompt_tokens": None, "completion_tokens": None}
    models: set[str] = set()
    by_model: dict[str, list[int | None]] = {}
    with open(path, encoding="utf-8") as f:
        for raw in f:
            try:
                line = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if attempt is not None and line.get("attempt") != attempt:
                continue
            calls += 1
            model = str(line.get("model", "?"))
            per = by_model.setdefault(model, [None, None])
            for i, k in enumerate(tokens):
                if isinstance(line.get(k), int):
                    tokens[k] = (tokens[k] or 0) + line[k]
                    per[i] = (per[i] or 0) + line[k]
            label = re.sub(r" \(attempt \d+\)$", "", str(line.get("label", "?")))
            models.add(f"{label}:{model}")
    def _n(v: int | None) -> str:
        return "?" if v is None else str(v)
    return {
        "tokens_in": tokens["prompt_tokens"],
        "tokens_out": tokens["completion_tokens"],
        "calls": calls,
        "models": ",".join(sorted(models)),
        "tokens_by_model": ",".join(
            f"{m}:{_n(i)}/{_n(o)}" for m, (i, o) in sorted(by_model.items())
        ),
    }


def _last_json_object(content: str, required: list[str]) -> dict[str, Any] | None:
    """Return the last JSON object in `content` with all `required` keys, or None.

    Models sometimes emit a valid object, then prose like "I notice one tag is
    not in the closed vocabulary. Correcting:", then a second (fenced) object.
    json.loads fails on that with "Extra data"; the last object is the one the
    model meant. Seen 2026-08-30 and 2026-10-08, both sinking the whole run.

    `required` (the schema's top-level required keys) keeps a truncated outer
    object from being "recovered" as one of its own nested entries.
    """
    decoder = json.JSONDecoder()
    last: dict[str, Any] | None = None
    i = content.find("{")
    while i != -1:
        try:
            obj, end = decoder.raw_decode(content, i)
        except json.JSONDecodeError:
            i = content.find("{", i + 1)
            continue
        if isinstance(obj, dict) and all(k in obj for k in required):
            last = obj
        i = content.find("{", end)
    return last


def _one_shot(
    client: OpenAI,
    *,
    prompt: str,
    schema: dict[str, Any],
    schema_name: str,
    model: str,
    timeout_s: int,
    headers: dict[str, str],
    max_tokens: int | None,
    label: str,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    """Single attempt: call the API, parse, validate. Raises on any failure."""
    kwargs: dict[str, Any] = dict(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        timeout=timeout_s,
        extra_headers=headers or None,
    )
    if bypass_cache:
        # LiteLLM's response cache keys on the request body, so an identical
        # retry gets the identical bad reply back (2026-10-08: attempt 2 came
        # back in 0.09s with the same token counts). LiteLLM's per-request
        # opt-out; set LLM_RETRY_NO_CACHE=0 for endpoints that reject unknown
        # body params.
        kwargs["extra_body"] = {"cache": {"no-cache": True}}

    # Structured-output mode is provider-dependent. LiteLLM-fronted Bedrock
    # Claude rejects json_schema (translated to output_config.format, a 400),
    # so LLM_RESPONSE_FORMAT lets the operator downgrade. json.loads runs on the
    # content regardless, so json_object/none still yield a dict.
    #   json_schema (default) — OpenAI/vLLM/llama.cpp strict structured output
    #   json_object           — ask for a JSON object without a schema
    #   none                  — omit response_format; rely on the prompt
    response_mode = os.environ.get("LLM_RESPONSE_FORMAT", "json_schema").strip().lower()
    if response_mode == "json_schema":
        kwargs["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "schema": schema,
                "strict": True,
            },
        }
    elif response_mode == "json_object":
        kwargs["response_format"] = {"type": "json_object"}
    elif response_mode == "none":
        pass
    else:
        raise RuntimeError(
            f"LLM_RESPONSE_FORMAT must be one of json_schema|json_object|none, "
            f"got {response_mode!r}"
        )
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens

    resp = client.chat.completions.create(**kwargs)

    usage = getattr(resp, "usage", None)
    if usage is not None:
        log.info(
            "%s: prompt_tokens=%s completion_tokens=%s total=%s",
            label,
            getattr(usage, "prompt_tokens", "?"),
            getattr(usage, "completion_tokens", "?"),
            getattr(usage, "total_tokens", "?"),
        )
    _append_usage(label, model, usage)

    if not getattr(resp, "choices", None):
        raise RuntimeError(f"llm response had no choices for {label}")

    finish = getattr(resp.choices[0], "finish_reason", None)
    content = resp.choices[0].message.content or ""
    txt = content.strip()
    if txt.startswith("```"):
        txt = txt.split("\n", 1)[1] if "\n" in txt else txt
        if txt.endswith("```"):
            txt = txt.rsplit("```", 1)[0]

    if finish == "content_filter":
        # The endpoint's content filter blocked the response: HTTP 200, empty
        # content, one completion token. Retrying the identical prompt can
        # never succeed, so raise a distinct type the retry loop won't catch —
        # callers that can subdivide the batch handle it instead.
        log.error("%s: blocked by endpoint content filter (finish_reason=content_filter)", label)
        raise ContentFilterError(f"llm response blocked by content filter for {label}")

    if finish == "length":
        # Truncated mid-response — almost always a degenerate repetition loop
        # hitting max_tokens. Don't bother trying to parse; surface a clear
        # error so the retry path takes over.
        log.error("%s: response truncated (finish_reason=length); first 2KB: %s",
                  label, content[:2000])
        raise RuntimeError(f"llm response truncated at max_tokens for {label}")

    try:
        parsed = json.loads(txt)
    except json.JSONDecodeError as e:
        parsed = _last_json_object(content, list(schema.get("required", [])))
        if parsed is None:
            log.error("%s: could not parse llm content as JSON: %s", label, e)
            log.error("%s: raw content (first 2KB): %s", label, content[:2000])
            raise RuntimeError(f"llm returned non-JSON content for {label}") from e
        log.warning("%s: content was not a single JSON object (%s); "
                    "using the last complete object in it", label, e)

    if not isinstance(parsed, dict):
        raise RuntimeError(f"llm returned non-object for {label}: {type(parsed).__name__}")
    return parsed


def call_llm(
    prompt: str,
    schema: dict[str, Any],
    schema_name: str,
    *,
    model: str,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    label: str = "llm",
    max_tokens: int | None = None,
    max_attempts: int = 2,
) -> dict[str, Any]:
    """Send a single-turn prompt and return a dict matching the schema.

    `max_tokens` caps the response length per attempt. When the model goes
    into a degenerate repetition loop, this fails fast at the cap instead of
    burning the model's full output budget.

    `max_attempts` controls how many times we'll retry on parse / truncation
    failures. The SDK already retries network and 5xx errors itself; this
    handles the case where the API returned 200 OK but the content was
    unparseable (truncation, repetition loop). Default is 2 (one retry).

    Raises RuntimeError if every attempt fails, and LLMEndpointError at once
    (no retry) when the SDK reports an HTTP status error or connection failure.
    """
    client = _client()
    headers = _extra_headers()
    log.info(
        "invoking llm (%s, model=%s, extra_headers=%s, max_tokens=%s, max_attempts=%d)",
        label, model, sorted(headers.keys()) or "none",
        max_tokens if max_tokens is not None else "unset",
        max_attempts,
    )

    retry_no_cache = os.environ.get("LLM_RETRY_NO_CACHE", "1").strip() != "0"
    last_err: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        if attempt > 1:
            log.warning("%s: retry %d/%d after parse/truncation failure",
                        label, attempt, max_attempts)
        try:
            return _one_shot(
                client,
                prompt=prompt,
                schema=schema,
                schema_name=schema_name,
                model=model,
                timeout_s=timeout_s,
                headers=headers,
                max_tokens=max_tokens,
                label=f"{label} (attempt {attempt})" if max_attempts > 1 else label,
                bypass_cache=attempt > 1 and retry_no_cache,
            )
        except RuntimeError as e:
            last_err = e
            continue
        except (openai.APIStatusError, openai.APIConnectionError) as e:
            status = getattr(e, "status_code", None)
            host = _base_url_host()
            msg = (
                f"{label}: LLM endpoint call failed: {type(e).__name__}"
                f" status={status if status is not None else 'none'}"
                f" model={model} base_url_host={host}"
            )
            log.error("%s", msg)
            raise LLMEndpointError(msg) from None

    # All attempts exhausted.
    raise RuntimeError(
        f"llm failed after {max_attempts} attempts for {label}: {last_err}"
    ) from last_err

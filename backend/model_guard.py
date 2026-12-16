"""Keep answering when OpenAI shuts a model down.

On 2026-12-16 every photo question failed: OpenAI had shut gpt-5 down on 11 Dec
and the files answer had no other model to try. `guard(client)` wraps an OpenAI
client so that a chat.completions, responses or images call whose model the API
reports as gone (404 "has been deprecated" / "does not exist", code
model_not_found) is sent again on the next model in MODEL_FALLBACKS
(IMAGE_FALLBACKS for images), with its arguments rebuilt for that model.

A gone model is remembered for the life of the process (one uvicorn worker), so
later calls go straight to its fallback instead of failing first. The first time
is printed (MODEL_GONE) and written to the audit log, and the admin page shows
it (see model_lifecycle.health). Every other error is raised unchanged, and a
model that is merely rejecting an argument is NOT treated as gone.
"""

from __future__ import annotations

import os
import sys
import threading
from datetime import datetime, timezone
from typing import Any


def _models(env: str, default: str) -> list[str]:
    return [m.strip() for m in os.getenv(env, default).split(",") if m.strip()]


# Two different generations, so one shutdown never takes the fallback with it.
MODEL_FALLBACKS = _models("MODEL_FALLBACKS", "gpt-5.6-terra,gpt-6.1-terra")
IMAGE_FALLBACKS = _models("IMAGE_FALLBACKS", "gpt-image-2.6-sunburst,gpt-image-2.6-flare")

_gone: dict[str, dict] = {}
_lock = threading.Lock()

# What the API says when the model itself is unavailable (not a bad argument).
_GONE_WORDS = ("has been deprecated", "does not exist", "do not have access", "model_not_found",
               "has been shut down", "no longer available", "has been retired")


def gone() -> dict[str, dict]:
    """{model: {"since", "fallback", "error"}} seen gone since this process started."""
    with _lock:
        return {m: dict(v) for m, v in _gone.items()}


def reset() -> None:
    """Forget every gone model (tests, or after the env has been fixed and reloaded)."""
    with _lock:
        _gone.clear()


def is_gone_error(e: Exception, model: str | None) -> bool:
    import openai

    if not isinstance(e, (openai.NotFoundError, openai.BadRequestError, openai.PermissionDeniedError)):
        return False
    if getattr(e, "code", None) == "model_not_found":
        return True
    text = str(e)
    if not model or model not in text:
        return False  # a missing file / container, or an argument error about something else
    low = text.lower()
    return isinstance(e, openai.NotFoundError) or any(w in low for w in _GONE_WORDS)


def _next_model(kind: str, model: str, tried: set[str]) -> str | None:
    chain = IMAGE_FALLBACKS if kind == "images" else MODEL_FALLBACKS
    with _lock:
        known_gone = set(_gone)
    return next((m for m in chain if m != model and m not in tried and m not in known_gone), None)


def _mark_gone(model: str, fallback: str | None, e: Exception) -> None:
    with _lock:
        first = model not in _gone
        _gone[model] = {"since": _gone.get(model, {}).get("since") or datetime.now(timezone.utc).isoformat(),
                        "fallback": fallback, "error": f"{type(e).__name__}: {str(e)[:300]}"}
    if not first:
        return
    print(f"MODEL_GONE: {model} → {fallback or 'no fallback left'} ({type(e).__name__})", file=sys.stderr)
    try:
        from audit import audit_log

        audit_log("model_unavailable", detail={"model": model, "fallback": fallback,
                                               "error_type": type(e).__name__, "error": str(e)[:300]})
    except Exception:  # noqa: BLE001 - logging must never cost the answer
        pass


# ── arguments for another model ─────────────────────────────────────────────

def _chat_kwargs(kw: dict, model: str) -> dict:
    """Chat Completions arguments for `model`: reasoning models take
    max_completion_tokens + reasoning_effort and no temperature; older chat models
    the reverse. A call written for an older model gets room to reason."""
    import llm
    import model_router

    kw = {**kw, "model": model}
    n = kw.pop("max_completion_tokens", None) or kw.pop("max_tokens", None)
    kw.pop("max_tokens", None)
    effort = kw.pop("reasoning_effort", None)
    temperature = kw.pop("temperature", None)
    if llm._is_reasoning_model(model):
        if n is not None:
            kw["max_completion_tokens"] = n if effort else n + 600
        want = effort or ("minimal" if temperature is not None else llm.LLM_REASONING_EFFORT)
        sent = model_router.effort_for(model, want)
        if sent:
            kw["reasoning_effort"] = sent
    else:
        if n is not None:
            kw["max_tokens"] = n
        if temperature is not None:
            kw["temperature"] = temperature
    return kw


def _responses_kwargs(kw: dict, model: str) -> dict:
    import llm
    import model_router

    kw = {**kw, "model": model}
    reasoning = kw.pop("reasoning", None) or {}
    if llm._is_reasoning_model(model):
        sent = model_router.effort_for(model, reasoning.get("effort") or "low")
        if sent:
            kw["reasoning"] = {**reasoning, "effort": sent}
    return kw


def _image_kwargs(kw: dict, model: str) -> dict:
    kw = {**kw, "model": model}
    if not model.startswith("gpt-image-1"):
        kw.pop("input_fidelity", None)  # gpt-image-1 only; newer models reject it
    return kw


_REBUILD = {"chat": _chat_kwargs, "responses": _responses_kwargs, "images": _image_kwargs}


def _rewind(kw: dict) -> None:
    """A failed upload (images.edit) has read its file; send it from the start."""
    for v in kw.values():
        if hasattr(v, "seek"):
            try:
                v.seek(0)
            except Exception:  # noqa: BLE001
                pass


def call(fn, kw: dict, kind: str) -> Any:
    model = kw.get("model")
    seen: set[str] = set()
    with _lock:
        known = dict(_gone)
    while model in known and model not in seen and known[model].get("fallback"):
        seen.add(model)
        model = known[model]["fallback"]
        kw = _REBUILD[kind](kw, model)
    tried: set[str] = set()
    while True:
        try:
            return fn(**kw)
        except Exception as e:
            model = kw.get("model")
            if not is_gone_error(e, model):
                raise
            tried.add(model)
            fallback = _next_model(kind, model, tried)
            _mark_gone(model, fallback, e)
            if fallback is None:
                raise
            kw = _REBUILD[kind](kw, fallback)
            _rewind(kw)


# ── the wrapper ─────────────────────────────────────────────────────────────

class _Endpoint:
    def __init__(self, target: Any, kind: str):
        self._target, self._kind = target, kind

    def create(self, **kw: Any) -> Any:
        return call(self._target.create, kw, self._kind)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)


class _Images:
    def __init__(self, target: Any):
        self._target = target

    def generate(self, **kw: Any) -> Any:
        return call(self._target.generate, kw, "images")

    def edit(self, **kw: Any) -> Any:
        return call(self._target.edit, kw, "images")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)


class _Chat:
    def __init__(self, target: Any):
        self._target = target
        self.completions = _Endpoint(target.completions, "chat")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)


class GuardedClient:
    """An OpenAI client whose chat / responses / images calls survive a shutdown.
    Everything else (files, containers, embeddings, audio, models) passes through."""

    def __init__(self, raw: Any):
        self._raw = raw
        self.chat = _Chat(raw.chat)
        self.responses = _Endpoint(raw.responses, "responses")
        self.images = _Images(raw.images)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw, name)


def guard(raw: Any) -> GuardedClient:
    return raw if isinstance(raw, GuardedClient) else GuardedClient(raw)

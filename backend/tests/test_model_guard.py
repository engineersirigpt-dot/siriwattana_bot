"""
Surviving an OpenAI model shutdown (2026-12-16: gpt-5 was shut down on 11 Dec,
every photo question failed and the user was told to check their internet).

- model_guard retries a call whose model OpenAI reports gone on a fallback, with
  arguments rebuilt for that model, remembers the model as gone, and leaves every
  other error alone;
- GPT-6 models get reasoning arguments and an effort they accept;
- usage is billed to the model that answered;
- the admin page learns which models are gone or shut down soon;
- a crash reaches the browser as a readable Thai error (CORS headers kept).
Offline.
"""

import io
from datetime import date
from types import SimpleNamespace as NS

import httpx
import openai
import pytest
from starlette.testclient import TestClient

import llm
import main
import model_guard
import model_lifecycle
import pricing


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    model_guard.reset()
    monkeypatch.setattr(model_guard, "MODEL_FALLBACKS", ["gpt-5.6-terra", "gpt-6.1-terra"])
    monkeypatch.setattr(model_guard, "IMAGE_FALLBACKS", ["gpt-image-2.6-sunburst", "gpt-image-2.6-flare"])
    audits: list = []
    import audit

    monkeypatch.setattr(audit, "audit_log", lambda action, **kw: audits.append((action, kw)))
    yield audits
    model_guard.reset()


def _err(cls, status, message, code=None):
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    body = {"message": message, "type": "invalid_request_error", "param": None, "code": code}
    return cls(message, response=httpx.Response(status, request=req), body=body)


def _deprecated(model):
    return _err(openai.NotFoundError, 404,
                f"Error code: 404 - {{'error': {{'message': 'The model `{model}` has been deprecated'}}}}")


class FakeEndpoint:
    """create() fails for the models in `dead`, otherwise records and answers."""

    def __init__(self, dead=(), error=None):
        self.dead, self.error, self.calls = set(dead), error, []

    def create(self, **kw):
        self.calls.append(kw)
        if self.error is not None:
            raise self.error
        if kw["model"] in self.dead:
            raise _deprecated(kw["model"])
        return NS(model=kw["model"], usage=NS(prompt_tokens=10, completion_tokens=5),
                  choices=[NS(message=NS(content="ok"))])

    generate = edit = create


def _client(endpoint):
    return model_guard.guard(NS(chat=NS(completions=endpoint), responses=endpoint, images=endpoint,
                                files="files-api"))


# ── what counts as "gone" ───────────────────────────────────────────────────

def test_the_real_shutdown_message_is_gone():
    assert model_guard.is_gone_error(_deprecated("gpt-5"), "gpt-5")
    assert model_guard.is_gone_error(_err(openai.BadRequestError, 400, "nope", code="model_not_found"), "x")
    assert model_guard.is_gone_error(
        _err(openai.NotFoundError, 404, "The model `gpt-9` does not exist or you do not have access to it."), "gpt-9")


def test_other_errors_are_not_gone():
    # a missing file / container
    assert not model_guard.is_gone_error(_err(openai.NotFoundError, 404, "No such File object: file-abc"), "gpt-5")
    # a rejected argument, even one that names the model
    assert not model_guard.is_gone_error(
        _err(openai.BadRequestError, 400, "Unsupported value: 'reasoning_effort' 'none' is not supported with gpt-6.2-sol"),
        "gpt-6.2-sol")
    assert not model_guard.is_gone_error(_err(openai.RateLimitError, 429, "insufficient_quota gpt-5"), "gpt-5")
    assert not model_guard.is_gone_error(ValueError("gpt-5 has been deprecated"), "gpt-5")


# ── chat ────────────────────────────────────────────────────────────────────

def test_a_gone_model_is_answered_by_the_fallback_and_remembered(_fresh):
    ep = FakeEndpoint(dead={"gpt-5"})
    c = _client(ep)
    res = c.chat.completions.create(model="gpt-5", messages=[], max_completion_tokens=8000, reasoning_effort="low")
    assert res.model == "gpt-5.6-terra"
    assert [k["model"] for k in ep.calls] == ["gpt-5", "gpt-5.6-terra"]
    assert ep.calls[1]["max_completion_tokens"] == 8000 and ep.calls[1]["reasoning_effort"] == "low"
    # next call goes straight to the fallback
    c.chat.completions.create(model="gpt-5", messages=[], max_completion_tokens=100, reasoning_effort="low")
    assert [k["model"] for k in ep.calls] == ["gpt-5", "gpt-5.6-terra", "gpt-5.6-terra"]
    assert model_guard.gone()["gpt-5"]["fallback"] == "gpt-5.6-terra"
    assert [a for a, _ in _fresh] == ["model_unavailable"]  # logged once


def test_a_classifier_call_written_for_an_old_model_gets_reasoning_arguments():
    ep = FakeEndpoint(dead={"gpt-4o-mini"})
    _client(ep).chat.completions.create(model="gpt-4o-mini", messages=[], temperature=0, max_tokens=5)
    sent = ep.calls[1]
    assert sent["model"] == "gpt-5.6-terra"
    assert "temperature" not in sent and "max_tokens" not in sent
    assert sent["max_completion_tokens"] == 605          # room to reason
    assert sent["reasoning_effort"] == "none"            # minimal → what gpt-5.6-terra takes


def test_a_reasoning_call_falling_back_to_an_older_model(monkeypatch):
    monkeypatch.setattr(model_guard, "MODEL_FALLBACKS", ["gpt-4.1"])
    ep = FakeEndpoint(dead={"gpt-6.2-sol"})
    _client(ep).chat.completions.create(model="gpt-6.2-sol", messages=[], max_completion_tokens=900,
                                        reasoning_effort="low", stream=True)
    assert ep.calls[1] == {"model": "gpt-4.1", "messages": [], "max_tokens": 900, "stream": True}


def test_the_fallback_skips_itself_and_models_already_gone():
    ep = FakeEndpoint(dead={"gpt-5.6-terra"})
    _client(ep).chat.completions.create(model="gpt-5.6-terra", messages=[], max_completion_tokens=10,
                                        reasoning_effort="low")
    assert [k["model"] for k in ep.calls] == ["gpt-5.6-terra", "gpt-6.1-terra"]


def test_when_every_fallback_is_gone_the_error_is_raised():
    ep = FakeEndpoint(dead={"gpt-5", "gpt-5.6-terra", "gpt-6.1-terra"})
    with pytest.raises(openai.NotFoundError):
        _client(ep).chat.completions.create(model="gpt-5", messages=[], max_completion_tokens=10)
    assert [k["model"] for k in ep.calls] == ["gpt-5", "gpt-5.6-terra", "gpt-6.1-terra"]
    assert model_guard.gone()["gpt-6.1-terra"]["fallback"] is None


def test_other_errors_are_raised_untouched_and_not_retried():
    boom = _err(openai.BadRequestError, 400, "Invalid 'messages[0]' for gpt-5")
    ep = FakeEndpoint(error=boom)
    with pytest.raises(openai.BadRequestError):
        _client(ep).chat.completions.create(model="gpt-5", messages=[{}], max_completion_tokens=10)
    assert len(ep.calls) == 1 and model_guard.gone() == {}


def test_everything_else_passes_through():
    assert _client(FakeEndpoint()).files == "files-api"


# ── responses (web search, agent, Code Interpreter) and images ─────────────

def test_responses_get_an_effort_the_fallback_accepts(monkeypatch):
    monkeypatch.setattr(model_guard, "MODEL_FALLBACKS", ["gpt-6.2-sol"])
    ep = FakeEndpoint(dead={"gpt-6.1-terra"})
    _client(ep).responses.create(model="gpt-6.1-terra", input="x", reasoning={"effort": "none"},
                                 tools=[{"type": "web_search"}])
    assert ep.calls[1]["model"] == "gpt-6.2-sol"
    assert ep.calls[1]["reasoning"] == {"effort": "low"}  # sol rejects none
    assert ep.calls[1]["tools"] == [{"type": "web_search"}]


def test_images_fall_back_without_gpt_image_1_arguments_and_resend_the_file():
    ep = FakeEndpoint(dead={"gpt-image-1"})
    f = io.BytesIO(b"png-bytes")
    f.read()  # the failed upload consumed it
    _client(ep).images.edit(model="gpt-image-1", image=f, prompt="p", input_fidelity="high")
    sent = ep.calls[1]
    assert sent["model"] == "gpt-image-2.6-sunburst" and "input_fidelity" not in sent
    assert f.read() == b"png-bytes"


# ── GPT-6 arguments ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("model,asked,sent", [
    ("gpt-6.2-sol", "minimal", "low"),    # sol rejects none / minimal
    ("gpt-6.2-sol", "none", "low"),
    ("gpt-6.1-terra", "minimal", "none"),
    ("gpt-6-luna", "low", "low"),
    ("gpt-6.4-sol", "minimal", "low"),    # an unlisted gpt-6.x
    ("gpt-5", "minimal", "minimal"),      # unchanged
    ("gpt-5.6-terra", "minimal", "none"),
])
def test_reasoning_effort_is_one_the_model_accepts(model, asked, sent):
    assert llm._is_reasoning_model(model)
    assert llm._model_kwargs(model, 100, asked) == {"max_completion_tokens": 100, "reasoning_effort": sent}


def test_classifier_kwargs_on_gpt6_luna():
    assert llm._classifier_kwargs("gpt-6-luna", 80) == {"max_completion_tokens": 680, "reasoning_effort": "none"}


def test_code_defaults_avoid_models_shutting_down_by_jan_2027():
    """The defaults written in the code (not this machine's env): none may be a
    model OpenAI shuts down on or before 2027-01-14."""
    import re
    from pathlib import Path

    root = Path(llm.__file__).parent
    found = {}
    for path in root.glob("*.py"):
        if path.name.startswith(("backfill_", "check_")):
            continue  # one-off scripts: they label old rows, they call no model
        src = path.read_text(encoding="utf-8")
        for env, default in re.findall(r'os\.getenv\(\s*"([A-Z_]*MODEL[A-Z_]*)"\s*,\s*"([^"]+)"', src):
            found[f"{path.name}:{env}"] = default
        for name, default in re.findall(r'_tier\("(\w+)",\s*"([^"]+)"', src):
            found[f"{path.name}:ROUTE_{name.upper()}_MODEL"] = default
    assert len(found) >= 10
    early = {m for m, (when, _r) in model_lifecycle.SHUTDOWN.items() if when <= "2027-01-14"}
    bad = {k: v for k, v in found.items() if pricing.canonical(v) in early}
    assert bad == {}


# ── billing the model that answered ─────────────────────────────────────────

def test_usage_names_the_model_that_answered():
    assert llm._label("gpt-5", "gpt-5-2025-08-07") == "gpt-5"
    assert llm._label("gpt-5", "gpt-5.6-terra-2026-03-01") == "gpt-5.6-terra"
    assert llm._label("gpt-4.1", None) == "gpt-4.1"
    res = NS(model="gpt-6.1-terra-2026-06-01", usage=NS(prompt_tokens=1_000_000, completion_tokens=0))
    u = llm._extract_usage(res, "gpt-5")
    assert u["model"] == "gpt-6.1-terra" and u["cost_usd"] == pytest.approx(1.00)


def test_dated_snapshots_are_priced():
    assert pricing.canonical("gpt-4.1-2025-04-14") == "gpt-4.1"
    assert pricing.get_pricing("gpt-6-luna-2026-05-18") == {"input": 0.10, "output": 0.50}
    assert pricing.is_known_model("gpt-6.2-sol") and not pricing.is_known_model("gpt-7")


# ── admin warning ───────────────────────────────────────────────────────────

def test_health_flags_gone_past_and_soon_models(monkeypatch):
    monkeypatch.setattr(model_lifecycle, "uses", lambda: [
        ("แชท", "LLM_MODEL", "gpt-4.1"),
        ("ไฟล์", "LLM_MODEL_FILES", "gpt-5"),
        ("คำนวณ", "LLM_MODEL_CALC", "gpt-5-mini"),
        ("รูป", "IMAGE_MODEL", "gpt-image-2"),
        ("ค้นเว็บ", "WEB_SEARCH_MODEL", "gpt-6.1-terra"),
        ("agent", "AGENT_MODEL", "gpt-6.1-terra"),
    ])
    model_guard._gone["gpt-5"] = {"since": "x", "fallback": "gpt-5.6-terra", "error": "404"}
    h = model_lifecycle.health(date(2026, 12, 16))
    level = {r["model"]: r["level"] for r in h["models"]}
    assert level == {"gpt-5": "gone", "gpt-5-mini": "past", "gpt-4.1": "soon",
                     "gpt-image-2": "ok", "gpt-6.1-terra": "ok"}
    assert [r["model"] for r in h["alerts"]] == ["gpt-5", "gpt-5-mini", "gpt-4.1"]
    gpt41 = next(r for r in h["models"] if r["model"] == "gpt-4.1")
    assert gpt41["days_left"] == 29 and gpt41["replacement"] == "gpt-6-luna"
    terra = next(r for r in h["models"] if r["model"] == "gpt-6.1-terra")
    assert terra["envs"] == ["WEB_SEARCH_MODEL", "AGENT_MODEL"]


def test_the_real_settings_list_every_model():
    envs = {env for _u, env, _m in model_lifecycle.uses()}
    assert {"LLM_MODEL", "LLM_MODEL_FILES", "PROOFREAD_MODEL", "CODE_INTERPRETER_MODEL",
            "SENSITIVITY_CLASSIFIER_MODEL", "TRANSLATE_MODEL", "IMAGE_MODEL"} <= envs


# ── a crash the browser can read ────────────────────────────────────────────

def test_a_crash_reaches_the_browser_as_thai_text(monkeypatch):
    monkeypatch.setattr(main, "audit_log", lambda *a, **kw: None)
    monkeypatch.setattr(main, "cors_origins", ["http://192.168.5.31:3031"])

    def boom():
        raise _deprecated("gpt-5")

    main.app.add_api_route("/__test_boom", boom, methods=["GET"])
    try:
        res = TestClient(main.app, raise_server_exceptions=False).get(
            "/__test_boom", headers={"Origin": "http://192.168.5.31:3031"})
        other = TestClient(main.app, raise_server_exceptions=False).get(
            "/__test_boom", headers={"Origin": "http://evil.example"})
    finally:
        main.app.router.routes = [r for r in main.app.router.routes if getattr(r, "path", "") != "/__test_boom"]
    assert res.status_code == 500
    assert res.headers["access-control-allow-origin"] == "http://192.168.5.31:3031"
    assert "ระบบขัดข้อง" in res.json()["detail"]
    assert "access-control-allow-origin" not in other.headers


# ── an effort set in the env that the model does not take (2026-12-16) ────

def test_every_env_effort_is_mapped_to_one_the_model_takes(monkeypatch):
    """prod had an effort of "minimal" (fine on gpt-5); gpt-5.6-terra rejected it
    with 400 and every photo question failed. Each place that sends an effort
    from the env must send the nearest one the model accepts."""
    import agent
    import code_interpreter
    import proofread

    monkeypatch.setattr(llm, "LLM_REASONING_EFFORT", "minimal")
    assert llm._model_kwargs("gpt-5.6-terra", 10)["reasoning_effort"] == "none"
    assert llm._model_kwargs("gpt-6.2-sol", 10)["reasoning_effort"] == "low"
    assert llm._effort_for("gpt-5.6-terra", "minimal") == "none"
    # the three places that send an effort of their own go through the same mapping
    for mod, call in ((proofread, "llm._effort_for(llm.PROOFREAD_MODEL, llm.PROOFREAD_REASONING_EFFORT)"),
                      (code_interpreter, "llm._effort_for(CI_MODEL, CI_REASONING_EFFORT)"),
                      (agent, "llm._effort_for(AGENT_MODEL, AGENT_REASONING_EFFORT)")):
        assert call in open(mod.__file__, encoding="utf-8").read(), mod.__name__

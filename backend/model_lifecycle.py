"""When OpenAI shuts down each model we use, and what the admin page should warn about.

Dates come from https://developers.openai.com/api/docs/deprecations (read
2026-12-14). Update SHUTDOWN when OpenAI announces more: the admin page warns
WARN_DAYS before a model in use reaches its date, and at once when a call has
found a model gone (model_guard).
"""

from __future__ import annotations

import os
from datetime import date

WARN_DAYS = int(os.getenv("MODEL_WARN_DAYS", "30"))

# model → (shutdown date, OpenAI's suggested replacement). Absent = nothing announced.
SHUTDOWN: dict[str, tuple[str, str]] = {
    "gpt-5": ("2026-12-11", "gpt-6.2-sol"),
    "gpt-5-mini": ("2026-12-11", "gpt-6.1-terra"),
    "gpt-5-nano": ("2026-12-11", "gpt-6-luna"),
    "gpt-5-pro": ("2026-12-11", "gpt-6.2-sol"),
    "o3": ("2026-12-11", "gpt-6.2-sol"),
    "o4-mini": ("2026-10-23", "gpt-5.6-terra"),
    "gpt-4.1-nano": ("2026-10-23", "gpt-5.6-luna"),
    "gpt-image-1": ("2026-12-01", "gpt-image-2.6-sunburst"),
    "gpt-image-1.5": ("2026-12-01", "gpt-image-2.6-sunburst"),
    "gpt-4.1": ("2027-01-14", "gpt-6-luna"),
    "gpt-4.1-mini": ("2027-01-14", "gpt-6-luna"),
    "gpt-4o": ("2027-01-14", "gpt-6-luna"),
    "gpt-4o-mini": ("2027-01-14", "gpt-6-luna"),
    "gpt-image-2": ("2027-02-10", "gpt-image-2.6-sunburst"),
    "whisper-1": ("2027-02-26", "gpt-transcribe"),
    "gpt-4o-transcribe": ("2027-02-26", "gpt-transcribe"),
    "gpt-4o-mini-transcribe": ("2027-02-26", "gpt-transcribe"),
    "gpt-5.1": ("2027-04-01", "gpt-6.2-sol"),
}


def uses() -> list[tuple[str, str, str]]:
    """(what it does, env var, model) for every model this server is set to use."""
    import agent
    import code_interpreter
    import context_manager
    import llm
    import model_router
    import rag_pg
    import sensitivity_classifier
    import translate_manual

    rows = [
        ("แชท", "LLM_MODEL", llm.LLM_MODEL),
        ("อ่านไฟล์/รูป, คำตอบข้อมูล MI และราคา", "LLM_MODEL_FILES", llm.LLM_MODEL_FILES),
        ("คำนวณ", "LLM_MODEL_CALC", llm.LLM_MODEL_CALC),
        ("แยกประเภทคำถาม, ค้นข้อมูล MI/ราคา", "LLM_MODEL_CLASSIFIER", llm.LLM_MODEL_CLASSIFIER),
        ("ตรวจข้อมูลลับ", "SENSITIVITY_CLASSIFIER_MODEL", sensitivity_classifier.CLASSIFIER_MODEL),
        ("ตรวจคำผิด", "PROOFREAD_MODEL", llm.PROOFREAD_MODEL),
        ("Code Interpreter, สร้างเอกสาร", "CODE_INTERPRETER_MODEL", code_interpreter.CI_MODEL),
        ("สรุปแชทยาว", "CONTEXT_SUMMARY_MODEL", context_manager.SUMMARY_MODEL),
        ("แปลเอกสาร", "TRANSLATE_MODEL", translate_manual.MODEL),
        ("ค้นเว็บ", "WEB_SEARCH_MODEL", llm.WEB_SEARCH_MODEL),
        ("agent", "AGENT_MODEL", agent.AGENT_MODEL),
        ("สร้างรูป", "IMAGE_MODEL", llm.IMAGE_MODEL),
        ("เขียนคำสั่งสร้างรูป", "IMAGE_PROMPT_MODEL", llm.IMAGE_PROMPT_MODEL),
        ("ไมค์", "TRANSCRIBE_MODEL", llm.TRANSCRIBE_MODEL),
        ("ไมค์ (ตัวที่สอง)", "TRANSCRIBE_FALLBACK_MODEL", llm.TRANSCRIBE_FALLBACK_MODEL),
        ("คลังความรู้", "EMBEDDING_MODEL", rag_pg.EMBEDDING_MODEL),
    ]
    rows += [(f"routing: {name}", f"ROUTE_{name.upper()}_MODEL", tier[0])
             for name, tier in model_router.TIERS.items()]
    return [r for r in rows if r[2]]


def _base(model: str) -> str:
    """gpt-5-2025-08-07 → gpt-5: a dated snapshot shuts down with its model."""
    import pricing

    return pricing.canonical(model)


def health(today: date | None = None) -> dict:
    """What the admin page shows: every model in use, its shutdown date, and
    `alerts` for any that is gone or shuts down within WARN_DAYS."""
    import model_guard

    today = today or date.today()
    gone = model_guard.gone()
    by_model: dict[str, dict] = {}
    for use, env, model in uses():
        row = by_model.setdefault(model, {"model": model, "uses": [], "envs": []})
        row["uses"].append(use)
        row["envs"].append(env)
    rows, alerts = [], []
    for model, row in by_model.items():
        when, replacement = SHUTDOWN.get(_base(model), (None, None))
        days = (date.fromisoformat(when) - today).days if when else None
        g = gone.get(model)
        row.update(shutdown=when, replacement=replacement, days_left=days,
                   gone=bool(g), fallback=(g or {}).get("fallback"))
        if g:
            row["level"] = "gone"
        elif days is not None and days <= 0:
            row["level"] = "past"
        elif days is not None and days <= WARN_DAYS:
            row["level"] = "soon"
        else:
            row["level"] = "ok"
        rows.append(row)
        if row["level"] != "ok":
            alerts.append(row)
    order = {"gone": 0, "past": 1, "soon": 2, "ok": 3}
    rows.sort(key=lambda r: (order[r["level"]], r["days_left"] if r["days_left"] is not None else 99999))
    alerts.sort(key=lambda r: order[r["level"]])
    return {"today": today.isoformat(), "warn_days": WARN_DAYS, "models": rows, "alerts": alerts}

# Read-only and free: which OpenAI models this server is set to use, whether this API key can
# still reach each one, and when each last answered a user. Prints model names and counts only:
# no key, no user, no question. GET /v1/models/<id> generates nothing, so it costs nothing.
#
#   docker exec -i siriwattana-backend-prod python - < backend/check_models.py
import sys

sys.stdout.reconfigure(encoding="utf-8")
import openai  # noqa: E402

import agent  # noqa: E402
import code_interpreter  # noqa: E402
import context_manager  # noqa: E402
import llm  # noqa: E402
import model_router  # noqa: E402
import rag_pg  # noqa: E402
import sensitivity_classifier  # noqa: E402
import translate_manual  # noqa: E402
from db_pg import get_pg_conn  # noqa: E402

# OpenAI's deprecations page, read 2026-12-14. Absent = no shutdown announced.
SHUTDOWN = {
    "gpt-5": "2026-12-11", "gpt-5-mini": "2026-12-11", "gpt-5-nano": "2026-12-11", "gpt-5-pro": "2026-12-11",
    "gpt-4.1": "2027-01-14", "gpt-4.1-mini": "2027-01-14", "gpt-4o": "2027-01-14", "gpt-4o-mini": "2027-01-14",
    "gpt-image-2": "2027-02-10", "whisper-1": "2027-02-26", "gpt-4o-transcribe": "2027-02-26",
    "gpt-5.1": "2027-04-01",
}

USES = [
    ("chat", "LLM_MODEL", llm.LLM_MODEL),
    ("files, images, MI/price answers", "LLM_MODEL_FILES", llm.LLM_MODEL_FILES),
    ("calculation", "LLM_MODEL_CALC", llm.LLM_MODEL_CALC),
    ("question sorting, MI/price lookup", "LLM_MODEL_CLASSIFIER", llm.LLM_MODEL_CLASSIFIER),
    ("sensitive-data check", "SENSITIVITY_CLASSIFIER_MODEL", sensitivity_classifier.CLASSIFIER_MODEL),
    ("proofreading", "PROOFREAD_MODEL", llm.PROOFREAD_MODEL),
    ("Code Interpreter, document engine", "CODE_INTERPRETER_MODEL", code_interpreter.CI_MODEL),
    ("long-chat summary", "CONTEXT_SUMMARY_MODEL", context_manager.SUMMARY_MODEL),
    ("document translation", "TRANSLATE_MODEL", translate_manual.MODEL),
    ("web search", "WEB_SEARCH_MODEL", llm.WEB_SEARCH_MODEL),
    ("agent", "AGENT_MODEL", agent.AGENT_MODEL),
    ("images", "IMAGE_MODEL", llm.IMAGE_MODEL),
    ("image prompts", "IMAGE_PROMPT_MODEL", llm.IMAGE_PROMPT_MODEL),
    ("voice", "TRANSCRIBE_MODEL", llm.TRANSCRIBE_MODEL),
    ("voice, second model", "TRANSCRIBE_FALLBACK_MODEL", llm.TRANSCRIBE_FALLBACK_MODEL),
    ("knowledge base", "EMBEDDING_MODEL", rag_pg.EMBEDDING_MODEL),
] + [(f"routing: {name}", f"ROUTE_{name.upper()}_MODEL", tier[0]) for name, tier in model_router.TIERS.items()]


def reach(model: str) -> str:
    try:
        llm._get_client().models.retrieve(model)
        return "ok"
    except openai.NotFoundError:
        return "GONE (404)"
    except Exception as e:  # noqa: BLE001 - network or key trouble is not "gone"
        return f"unknown ({type(e).__name__})"


if __name__ == "__main__":
    print(f"routing mode: {model_router.MODEL_ROUTING_MODE}\n\n== models in use")
    state = {m: reach(m) for m in sorted({m for _, _, m in USES if m})}
    for use, env, model in USES:
        if model:
            print(f"{state[model]:<12} {model:<24} shutdown {SHUTDOWN.get(model, '-'):<11} {use}  [{env}]")

    print("\n== answers per model and feature since 1 Dec (last one, Bangkok time)")
    with get_pg_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT model, feature, count(*), count(*) FILTER (WHERE created_at >= '2026-12-11+07'), "
            "to_char(max(created_at) AT TIME ZONE 'Asia/Bangkok', 'DD Mon HH24:MI') FROM ai_usage_log "
            "WHERE NOT backfilled AND created_at >= '2026-12-01+07' GROUP BY 1, 2 ORDER BY 1, 2")
        for model, feature, n, after, last in cur.fetchall():
            print(f"{model or '-':<24} {feature:<20} {n:>6}  from 11 Dec: {after:>5}  last {last}")

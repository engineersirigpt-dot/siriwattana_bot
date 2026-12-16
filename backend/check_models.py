# Read-only and free: which OpenAI models this server is set to use, when OpenAI shuts each
# down, which ones real calls found gone, and which models answered users in the last 7 days.
# Prints model names and counts only: no key, no user, no question.
#
# Why not ask OpenAI "does this model exist?": on 2026-12-16 GET /v1/models/gpt-5 still said
# yes while every gpt-5 call failed with 404 "has been deprecated". Real errors are the proof.
#
#   docker exec -i siriwattana-backend-prod python - < backend/check_models.py
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

sys.stdout.reconfigure(encoding="utf-8")
import model_lifecycle  # noqa: E402
import model_router  # noqa: E402
from db_pg import get_pg_conn  # noqa: E402

LABEL = {"gone": "GONE", "past": "PAST DATE", "soon": "SOON", "ok": "ok"}

if __name__ == "__main__":
    h = model_lifecycle.health()
    print(f"routing mode: {model_router.MODEL_ROUTING_MODE} · today {h['today']} · warns {h['warn_days']} days ahead")
    print("\n== models in use")
    for r in h["models"]:
        when = f"shutdown {r['shutdown']} ({r['days_left']} days) → {r['replacement']}" if r["shutdown"] else "no shutdown announced"
        print(f"{LABEL[r['level']]:<10} {r['model']:<24} {when}")
        print(f"{'':<10} {', '.join(r['envs'])}")

    since = datetime.now(timezone.utc) - timedelta(days=7)
    gone, failed = Counter(), Counter()
    try:
        with open("/app/data/audit.log", encoding="utf-8") as f:
            for line in f:
                if '"model_unavailable"' not in line and "deprecated" not in line and "model_not_found" not in line:
                    continue
                try:
                    x = json.loads(line)
                    if datetime.fromisoformat(x["timestamp"]) < since:
                        continue
                except (ValueError, KeyError):
                    continue
                d = x.get("detail") or {}
                if x.get("action") == "model_unavailable":
                    gone[f"{d.get('model')} → {d.get('fallback')}"] += 1
                else:
                    failed[f"{x.get('action')} {d.get('error_type')}"] += 1
    except FileNotFoundError:
        print("\n(no audit log here)")
    print("\n== last 7 days: models found gone (and the fallback used)")
    for k, n in gone.most_common() or [("none", 0)]:
        print(f"  {k}  ×{n}")
    print("== last 7 days: requests that failed on a gone model")
    for k, n in failed.most_common() or [("none", 0)]:
        print(f"  {k}  ×{n}")

    print("\n== answers per model and feature, last 7 days (last one, Bangkok time)")
    with get_pg_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT model, feature, count(*), to_char(max(created_at) AT TIME ZONE 'Asia/Bangkok', 'DD Mon HH24:MI') "
            "FROM ai_usage_log WHERE NOT backfilled AND created_at >= now() - interval '7 days' "
            "GROUP BY 1, 2 ORDER BY 1, 2")
        for model, feature, n, last in cur.fetchall():
            print(f"  {model or '-':<24} {feature:<20} {n:>6}  last {last}")

# Read-only: one AE's approved estimates in a month, as the bot counts them — to compare
# with the estimate system's own screen (2026-12-03: the bot counted 97 for an AE whose
# "AI Estimate Packaging" list showed 41). Prints estimate numbers, type, which system,
# approval and creation dates, and the job each is a copy/revision of — no prices, no names.
#
#   docker exec -i siriwattana-backend-prod python - "<AE name>" 2026-11 < backend/check_ae_quotes.py
import collections
import datetime as dt
import sys

sys.stdout.reconfigure(encoding="utf-8")
import factory  # noqa: E402
import priced_jobs as pj  # noqa: E402

name = factory.safe_keyword(sys.argv[1] if len(sys.argv) > 1 else "") or ""
month = sys.argv[2] if len(sys.argv) > 2 else dt.date.today().strftime("%Y-%m")
first = dt.date.fromisoformat(month + "-01")
last = (first + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)

with factory.session() as s:
    emps = s.run(f"SELECT DISTINCT emp_id FROM {pj._AE_VIEW} WITH (NOLOCK) WHERE {pj.name_match('emp_name', name)}")
print(f"AEs matching the name: {len(emps)}")
for e in emps:
    emp = str(e["emp_id"]).strip()
    d = pj.search({"status": "approve", "date_from": first, "date_to": last, "keyword": None, "sale_ids": None,
                   "mine_emp": emp})
    rows = d["rows"]
    print(f"\n== AE {emp}: {d['count']} approved in {month} (approval date)")
    print("  by system:", dict(collections.Counter(r.get("source_system") or "-" for r in rows)))
    print("  by type:", dict(collections.Counter(r.get("est_type") or "-" for r in rows)))
    print("  by number prefix:", dict(collections.Counter(str(r.get("job_id") or "")[:3] for r in rows)))
    made = collections.Counter(str(r.get("created") or "")[:7] for r in rows)
    print("  by month created:", dict(sorted(made.items())))
    print(f"  different job names: {len({(r.get('job_name') or '').strip() for r in rows})}")
    with factory.session() as s:
        refs = {r["job_id"]: r for r in s.run(
            f"SELECT l.job_id, l.rfq_reference, l.ref_copy_rfq, l.doc_type FROM {pj._LIST} l WITH (NOLOCK) "
            f"WHERE l.sale_id = '{emp}' AND l.status_id = 3 AND l.estimate_date >= '{first}' "
            f"AND l.estimate_date < '{last + dt.timedelta(days=1)}'")}
    print("  number | type | system | approved | created | doc_type | copy of")
    for r in sorted(rows, key=lambda r: str(r.get("estimate_date") or "")):
        ref = refs.get(r.get("job_id")) or {}
        print(f"  {r.get('job_id')} | {r.get('est_type') or '-'} | {r.get('source_system') or '-'} | "
              f"{str(r.get('estimate_date') or '-')[:16]} | {str(r.get('created') or '-')[:10]} | "
              f"{ref.get('doc_type') or '-'} | {ref.get('ref_copy_rfq') or ref.get('rfq_reference') or '-'}")

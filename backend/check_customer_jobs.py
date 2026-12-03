# Read-only check of the customer-jobs lookup ("งานของลูกค้า X ถึงไหนบ้าง") on the live MI data:
# how long it takes, whether an independent count agrees, and whether sample jobs show the
# same shipped quantity and last production as the single-job lookup (checked against the
# MI screens on 2026-11-18). SELECT only.
#
# Before deploying, put the new factory.py in front of it:
#   cat backend/factory.py backend/check_customer_jobs.py | docker exec -i siriwattana-backend-prod python - [keyword ...]
# After deploying:
#   docker exec -i siriwattana-backend-prod python - [keyword ...] < backend/check_customer_jobs.py
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
if "customer_jobs" not in globals():
    from factory import _bangkok_today, customer_jobs, job_overview, safe_keyword, session  # noqa: F401

OPEN = """FROM mi.dbo.mi m WITH (NOLOCK)
    LEFT JOIN mi.dbo.customer c WITH (NOLOCK) ON c.custID = m.custid
    WHERE m.createDate >= DATEADD(day, -240, GETDATE()) AND ISNULL(m.cancelJob, 0) = 0
      AND ISNULL(m.deleteJob, 0) = 0 AND m.job_name NOT LIKE N'%ยกเลิก%'
      AND NOT EXISTS (SELECT 1 FROM mi.dbo.mi_close_job z WITH (NOLOCK) WHERE z.job_id = m.jobid)"""


def _num(v):
    return float(v or 0)


def _check_samples(rows):
    """One job per stage: shipped and last production against the single-job lookup."""
    seen, out = set(), []
    for r in rows:
        if r.get("stage") in seen:
            continue
        seen.add(r.get("stage"))
        o = job_overview(r["jobid"])
        d = (o.get("delivered") or [{}])[0]
        pl = (o.get("pallets") or [{}])[0]
        shipped = max(_num(d.get("qty")), _num(pl.get("issued_pieces")))
        ends = [p.get("last_end") for p in o.get("production") or [] if p.get("last_end")]
        last = max(ends) if ends else None
        ok = shipped == _num(r.get("delivered")) and str(last or "")[:16] == str(r.get("last_prod") or "")[:16]
        out.append(f"    {r['jobid']} {r.get('stage'):<11} shipped {_num(r.get('delivered')):,.0f} vs {shipped:,.0f} | "
                   f"last prod {str(r.get('last_prod') or '-')[:16]} vs {str(last or '-')[:16]} -> {'OK' if ok else 'DIFF'}")
    return out


def main():
    keywords = sys.argv[1:]
    with session() as s:
        top = s.run(f"SELECT TOP 2 c.custName, COUNT(*) AS n {OPEN} AND c.custName IS NOT NULL "
                    "GROUP BY c.custName ORDER BY COUNT(*) DESC")
    print("customers with the most open jobs:", ", ".join(f"{t['custName']} ({t['n']})" for t in top))
    keywords += [t["custName"] for t in top]
    for kw in keywords or ["IMAGO"]:
        k = safe_keyword(kw)
        print(f"\n== {kw}")
        if not k:
            print("  keyword dropped (too short)")
            continue
        t0 = time.time()
        d = customer_jobs({"kind": "customer", "keyword": k})
        secs = time.time() - t0
        with session() as s:
            n = s.run(f"SELECT COUNT(*) AS n {OPEN} AND (c.custName LIKE N'%{k}%' OR m.custid = '{k}' "
                      f"OR m.job_name LIKE N'%{k}%')")[0]["n"]
        print(f"  {d['count']} open jobs in {secs:.1f} s (independent count {n} -> {'OK' if n == d['count'] else 'DIFF'})"
              f"{' CAPPED' if d.get('capped') else ''}")
        print(f"  stages {d['stages']} · late {d['late']}")
        print("  matched customers:", ", ".join(f"{a} ({b})" for a, b in d["customers"][:5]),
              f"... {len(d['customers'])} in all" if len(d["customers"]) > 5 else "")
        for line in _check_samples(d["rows"]):
            print(line)


main()

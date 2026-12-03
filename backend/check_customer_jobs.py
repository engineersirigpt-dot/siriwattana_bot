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


def _breakdown(k, rows, today):
    """Where the 'no production record' jobs come from: J jobs vs numeric (26xxxxxx) ones,
    how old their due dates are, and whether anything else in MI points at them."""
    t = str(today)
    kinds = {}
    for r in rows:
        kind = "J" if str(r["jobid"]).upper().startswith("J") else "num"
        due = str(r.get("due1") or "")
        if len(due) != 10:
            age = "no due"
        elif due >= t:
            age = "due ahead"
        else:
            days = (today - __import__("datetime").date.fromisoformat(due)).days
            age = "late <=30d" if days <= 30 else ("late 31-90d" if days <= 90 else "late >90d")
        key = (kind, r.get("stage"))
        kinds.setdefault(key, {}).setdefault(age, 0)
        kinds[key][age] += 1
    print("  by job kind / stage / due date:")
    for (kind, stage), ages in sorted(kinds.items()):
        print(f"    {kind:<3} {stage:<11} {sum(ages.values()):>4}  {dict(sorted(ages.items()))}")
    with session() as s:
        for kind, cond in (("num", "m.jobid NOT LIKE 'J%'"), ("J", "m.jobid LIKE 'J%'")):
            q = s.run(f"""SELECT COUNT(*) AS n,
                SUM(CASE WHEN ISNULL(m.parent_jobid, '') <> '' THEN 1 ELSE 0 END) AS is_child,
                SUM(CASE WHEN EXISTS (SELECT 1 FROM mi.dbo.mi m2 WITH (NOLOCK) WHERE m2.parent_jobid = m.jobid)
                    THEN 1 ELSE 0 END) AS has_child,
                SUM(CASE WHEN EXISTS (SELECT 1 FROM mi.dbo.machine_planning p WITH (NOLOCK) WHERE p.jobid = m.jobid)
                    THEN 1 ELSE 0 END) AS has_plan,
                SUM(CASE WHEN EXISTS (SELECT 1 FROM mi.dbo.mi_delivery d WITH (NOLOCK) WHERE d.JobId = m.jobid)
                    THEN 1 ELSE 0 END) AS has_delivery_request,
                SUM(CASE WHEN EXISTS (SELECT 1 FROM mi.dbo.FG_Product_Pallet f WITH (NOLOCK) WHERE f.job_id = m.jobid)
                    THEN 1 ELSE 0 END) AS has_fg_pallet,
                SUM(CASE WHEN EXISTS (SELECT 1 FROM QC_MASTER.dbo.tb_qc_head h WITH (NOLOCK) WHERE h.job_id = m.jobid)
                    THEN 1 ELSE 0 END) AS has_qc,
                SUM(CASE WHEN EXISTS (SELECT 1 FROM mi.dbo.mi m3 WITH (NOLOCK) WHERE m3.custid = m.custid
                    AND m3.job_name = m.job_name AND m3.jobid <> m.jobid AND m3.jobid LIKE 'J%') THEN 1 ELSE 0 END)
                    AS same_name_j_job
                {OPEN} AND (c.custName LIKE N'%{k}%' OR m.custid = '{k}' OR m.job_name LIKE N'%{k}%') AND {cond}""")[0]
            print(f"  {kind} jobs, open: " + ", ".join(f"{a} {b}" for a, b in q.items()))
        if not getattr(_breakdown, "cols_done", False):
            _breakdown.cols_done = True
            cols = s.run("""SELECT COLUMN_NAME FROM mi.INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = 'mi'
                AND (COLUMN_NAME LIKE '%type%' OR COLUMN_NAME LIKE '%kind%' OR COLUMN_NAME LIKE '%group%'
                     OR COLUMN_NAME LIKE '%cat%' OR COLUMN_NAME LIKE '%status%' OR COLUMN_NAME LIKE '%ref%'
                     OR COLUMN_NAME LIKE '%source%' OR COLUMN_NAME LIKE '%order%' OR COLUMN_NAME LIKE '%sale%')""")
            names = [c["COLUMN_NAME"] for c in cols]
            print("  mi columns that may tell job kinds apart:", ", ".join(names) or "-")
            # values only for code-like columns: no name / person columns, at most 20 distinct values
            skip = ("name", "sale", "emp", "user", "contact", "by", "remark", "note", "addr", "tel", "mail")
            for col in names:
                if any(w in col.lower() for w in skip):
                    continue
                try:
                    nd = s.run(f"SELECT COUNT(DISTINCT CONVERT(nvarchar(40), m.[{col}])) AS n {OPEN}")[0]["n"]
                    if nd > 20:
                        print(f"    {col}: {nd} distinct values (not listed)")
                        continue
                    parts = []
                    for kind, cond in (("num", "m.jobid NOT LIKE 'J%'"), ("J", "m.jobid LIKE 'J%'")):
                        vals = s.run(f"""SELECT TOP 4 LEFT(CONVERT(nvarchar(40), m.[{col}]), 20) AS v, COUNT(*) AS n
                            {OPEN} AND {cond} GROUP BY LEFT(CONVERT(nvarchar(40), m.[{col}]), 20)
                            ORDER BY COUNT(*) DESC""")
                        parts.append(f"{kind}: " + ", ".join(f"{v['v']} ({v['n']})" for v in vals))
                    print(f"    {col}: " + " | ".join(parts))
                except Exception as e:
                    print(f"    {col}: skipped ({type(e).__name__})")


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
        _breakdown(k, d["rows"], _bangkok_today())


main()

# Read-only check of the customer-jobs lookup ("งานของลูกค้า X ถึงไหนบ้าง") on the live MI data:
# how long it takes, whether an independent count agrees, and whether sample jobs show the
# same shipped quantity and last production as the single-job lookup (checked against the
# MI screens on 2026-11-18). SELECT only.
#
# It also checks what the mi rows with docType 'est' (the numeric 26xxxxxx ids, found
# 2026-12-03) are: whether any is ever produced, shipped or closed, whether a J job points
# back at them, and how many of them the due / overdue lookups count.
#
# Before deploying, put the new factory.py in front of it:
#   cat backend/factory.py backend/check_customer_jobs.py | docker exec -i siriwattana-backend-prod python - [keyword ...]
# After deploying:
#   docker exec -i siriwattana-backend-prod python - [keyword ...] < backend/check_customer_jobs.py
import datetime as _dt
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
if "customer_jobs" not in globals():
    from factory import _bangkok_today, customer_jobs, due_queries, job_overview, safe_keyword, session  # noqa: F401

OPEN = """FROM mi.dbo.mi m WITH (NOLOCK)
    LEFT JOIN mi.dbo.customer c WITH (NOLOCK) ON c.custID = m.custid
    WHERE m.createDate >= DATEADD(day, -240, GETDATE()) AND ISNULL(m.docType, '') <> 'est' AND ISNULL(m.cancelJob, 0) = 0
      AND ISNULL(m.deleteJob, 0) = 0 AND m.job_name NOT LIKE N'%ยกเลิก%'
      AND NOT EXISTS (SELECT 1 FROM mi.dbo.mi_close_job z WITH (NOLOCK) WHERE z.job_id = m.jobid)"""


def _num(v):
    return float(v or 0)


def _count(s, sql):
    # SQL Server refuses SUM(CASE WHEN EXISTS ...) — one COUNT per question instead
    try:
        return s.run(sql)[0]["n"]
    except Exception as e:
        return f"error {str(e)[:40]}"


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


def _breakdown(rows, today):
    """Stage by job kind (J vs numeric) and by how far past its due date each job is."""
    kinds = {}
    for r in rows:
        kind = "J" if str(r["jobid"]).upper().startswith("J") else "num"
        due = str(r.get("due1") or "")
        if len(due) != 10:
            age = "no due"
        elif due >= str(today):
            age = "due ahead"
        else:
            days = (today - _dt.date.fromisoformat(due)).days
            age = "late <=30d" if days <= 30 else ("late 31-90d" if days <= 90 else "late >90d")
        kinds.setdefault((kind, r.get("stage")), {}).setdefault(age, 0)
        kinds[(kind, r.get("stage"))][age] += 1
    print("  by job kind / stage / due date:")
    for (kind, stage), ages in sorted(kinds.items()):
        print(f"    {kind:<3} {stage:<11} {sum(ages.values()):>4}  {dict(sorted(ages.items()))}")


def _doctype_overview(today):
    print("\n== all customers, mi rows created in the last 480 days")
    recent = "FROM mi.dbo.mi m WITH (NOLOCK) WHERE m.createDate >= DATEADD(day, -480, GETDATE())"
    with session() as s:
        try:
            r = s.run(f"SELECT ISNULL(m.docType, '(none)') AS t, COUNT(*) AS n, "
                      f"SUM(CASE WHEN m.jobid LIKE 'J%' THEN 1 ELSE 0 END) AS j_ids {recent} "
                      "GROUP BY ISNULL(m.docType, '(none)') ORDER BY COUNT(*) DESC")
            print("  docType: " + ", ".join(f"{x['t']} {x['n']} (J ids {x['j_ids']})" for x in r))
        except Exception as e:
            print(f"  docType: error {str(e)[:60]}")
        checks = {
            "closed": "EXISTS (SELECT 1 FROM mi.dbo.mi_close_job z WITH (NOLOCK) WHERE z.job_id = m.jobid)",
            "cancelled": "(ISNULL(m.cancelJob, 0) = 1 OR ISNULL(m.deleteJob, 0) = 1)",
            "time_sheet": "EXISTS (SELECT 1 FROM mi.dbo.timesheet_header t WITH (NOLOCK) WHERE t.header_jobid = m.jobid)",
            "machine_plan": "EXISTS (SELECT 1 FROM mi.dbo.machine_planning p WITH (NOLOCK) WHERE p.jobid = m.jobid)",
            "docket": "EXISTS (SELECT 1 FROM mi.dbo.mi_delivery_docket_detail d WITH (NOLOCK) WHERE d.jobid = m.jobid)",
            "fg_pallet": "EXISTS (SELECT 1 FROM mi.dbo.FG_Product_Pallet f WITH (NOLOCK) WHERE f.job_id = m.jobid)",
            "delivery_request": "EXISTS (SELECT 1 FROM mi.dbo.mi_delivery d WITH (NOLOCK) WHERE d.JobId = m.jobid)",
        }
        for t in ("est", "job"):
            base = f"{recent} AND ISNULL(m.docType, '') = '{t}'"
            total = _count(s, f"SELECT COUNT(*) AS n {base}")
            parts = [f"{name} {_count(s, f'SELECT COUNT(*) AS n {base} AND {expr}')}" for name, expr in checks.items()]
            print(f"  {t}: {total} rows — " + ", ".join(parts))
        # does a J job point back at an est row? Looked up from the J side so the est id is a seek
        # (the other way round scanned mi once per est row and did not finish on prod)
        for col in ("jobid_rfqReference", "rfq_ref"):
            n = _count(s, f"SELECT COUNT(*) AS n {recent} AND ISNULL(m.docType, '') = 'job' AND EXISTS "
                          f"(SELECT 1 FROM mi.dbo.mi e WITH (NOLOCK) WHERE e.jobid = CONVERT(varchar(40), m.{col}) "
                          "AND ISNULL(e.docType, '') = 'est')")
            print(f"  J jobs whose {col} is an est row: {n}")
        # what a J job's reference columns hold (ids only)
        try:
            r = s.run(f"""SELECT TOP 5 m.jobid, CONVERT(nvarchar(40), m.jobid_rfqReference) AS ref1,
                    CONVERT(nvarchar(40), m.rfq_ref) AS ref2 {recent} AND ISNULL(m.docType, '') = 'job'
                    AND (ISNULL(CONVERT(nvarchar(40), m.jobid_rfqReference), '') <> ''
                         OR ISNULL(CONVERT(nvarchar(40), m.rfq_ref), '') <> '')
                    ORDER BY m.createDate DESC""")
            print("  J jobs' references: " + "; ".join(f"{x['jobid']} -> {x['ref1']} / {x['ref2']}" for x in r))
            est_ids = [r[0]["ref1"]] if r and r[0].get("ref1") else []
        except Exception as e:
            print(f"  J jobs' references: error {str(e)[:60]}")
            est_ids = []
    # asking about an estimate number: the bot follows the job opened from it
    for est_id in est_ids + ["26050258"]:
        t0 = time.time()
        try:
            o = job_overview(est_id)
            print(f"  ask {est_id}: answered about {(o.get('master') or {}).get('jobid')} · from_est {o.get('from_est')} · "
                  f"jobs_opened {o.get('jobs_opened')} · {time.time() - t0:.1f} s")
        except Exception as e:
            print(f"  ask {est_id}: error {str(e)[:60]}")
    # what the due / overdue lookups count today, and how much of it is 'est'
    monday = today - _dt.timedelta(days=today.weekday())
    for label, p in (("overdue (last 30 days)", {"kind": "overdue", "keyword": None}),
                     ("due this week", {"kind": "due", "keyword": None, "date_from": monday,
                                        "date_to": monday + _dt.timedelta(days=6)})):
        _, by_day = due_queries(p, today)
        with session() as s:
            try:
                every = sum(int(x["n"] or 0) for x in s.run(by_day))
                est = sum(int(x["n"] or 0) for x in s.run(
                    by_day.replace(" GROUP BY m.due1", " AND ISNULL(m.docType, '') = 'est' GROUP BY m.due1")))
                print(f"  {label}: {every} counted now, of which est {est} -> {every - est} without est")
            except Exception as e:
                print(f"  {label}: error {str(e)[:60]}")


def main():
    today = _bangkok_today()
    keywords = sys.argv[1:]
    with session() as s:
        top = s.run(f"SELECT TOP 2 c.custName, COUNT(*) AS n {OPEN} AND c.custName IS NOT NULL "
                    "GROUP BY c.custName ORDER BY COUNT(*) DESC")
    print("customers with the most open jobs:", ", ".join(f"{t['custName']} ({t['n']})" for t in top))
    keywords += [t["custName"] for t in top]
    _doctype_overview(today)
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
        _breakdown(d["rows"], today)


main()

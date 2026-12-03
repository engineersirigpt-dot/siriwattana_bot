# Read-only check of the production lookup ("วันนี้มีงานไหนผลิตบ้าง") on the live MI data:
# the time-sheet and machine-plan columns and indexes (catalogue only), how long the
# lookup takes for a few ranges, and whether sample jobs show the same machines as the
# single-job lookup (checked against the MI JOB SUMMARY on 2026-11-18). SELECT only.
#
# Before deploying, put the new factory.py in front of it:
#   cat /tmp/factory_new.py /tmp/check_production.py | docker exec -i siriwattana-backend-prod python -
import datetime as _dt
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
if "production" not in globals():
    from factory import _PROD_JOB, _bangkok_today, job_overview, production, session  # noqa: F401

TABLES = ("timesheet_header", "timesheet_item", "machine_planning")


def catalogue():
    with session() as s:
        for t in TABLES:
            try:
                cols = s.run(f"SELECT COLUMN_NAME AS c, DATA_TYPE AS t FROM mi.INFORMATION_SCHEMA.COLUMNS "
                             f"WHERE TABLE_NAME = '{t}' ORDER BY ORDINAL_POSITION")
                n = s.run(f"SELECT SUM(p.rows) AS n FROM mi.sys.partitions p WHERE p.index_id IN (0, 1) "
                          f"AND p.object_id = OBJECT_ID('mi.dbo.{t}')")[0]["n"]
                print(f"{t}: {n} rows · " + ", ".join(f"{c['c']} {c['t']}" for c in cols))
                idx = s.run(f"""SELECT i.name AS i, c.name AS c FROM mi.sys.indexes i
                    JOIN mi.sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
                    JOIN mi.sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
                    WHERE i.object_id = OBJECT_ID('mi.dbo.{t}') AND ic.is_included_column = 0
                    ORDER BY i.name, ic.key_ordinal""")
                by = {}
                for r in idx:
                    by.setdefault(r["i"], []).append(r["c"])
                print("  indexes: " + ("; ".join(f"{k}({', '.join(v)})" for k, v in by.items()) or "none"))
            except Exception as e:
                print(f"{t}: error {str(e)[:80]}")


def run(label, p):
    t0 = time.time()
    try:
        d = production(p)
    except Exception as e:
        print(f"\n== {label}: error {str(e)[:120]}")
        return None
    secs = time.time() - t0
    print(f"\n== {label}: {secs:.1f} s")
    if "actual_range" in d:
        print(f"  produced {d['actual_range'][0]}..{d['actual_range'][1]}: {d.get('actual_jobs')} jobs on "
              f"{len(d['actual_machines'])} machines · {len(d['actual'])} machine-job rows")
        for m in d["actual_machines"][:8]:
            print(f"    {m.get('machine_name') or m.get('machine_id')}: {m.get('jobs')} jobs · qty {m.get('qty')} · "
                  f"waste {m.get('waste')}")
    if "plan_range" in d:
        print(f"  planned {d['plan_range'][0]}..{d['plan_range'][1]}: {d.get('plan_jobs')} jobs on "
              f"{len(d['plan_machines'])} machines · {len(d['plan'])} rows")
        for r in d["plan"][:5]:
            print(f"    {r.get('plan_date')} {r.get('machine_name') or r.get('machine_id')} {r.get('jobid')} "
                  f"x{r.get('rounds')}")
    return d


def compare(d, today):
    """Sample jobs produced today: the single-job lookup must show the same machine running today."""
    seen = set()
    for r in d.get("actual") or []:
        if r["jobid"] in seen or len(seen) >= 3:
            continue
        seen.add(r["jobid"])
        o = job_overview(r["jobid"])
        mine = [x for x in o.get("production") or [] if x.get("machine_id") == r.get("machine_id")]
        last = max((x.get("last_end") for x in mine if x.get("last_end")), default=None)
        ok = bool(mine) and last is not None and last.date() >= today
        print(f"  {r['jobid']} on {r.get('machine_name') or r.get('machine_id')}: lookup qty {r.get('qty')} today · "
              f"job lookup last run {last} -> {'OK' if ok else 'DIFF'}")


def unmatched(today):
    """Time-sheet rows today that reach no job (left out of the lookup)."""
    with session() as s:
        try:
            r = s.run(f"""SELECT COUNT(*) AS items, SUM(CASE WHEN {_PROD_JOB} IS NULL THEN 1 ELSE 0 END) AS no_job
                FROM mi.dbo.timesheet_item i WITH (NOLOCK)
                JOIN mi.dbo.timesheet_header h WITH (NOLOCK) ON h.header_id = i.header_id
                LEFT JOIN mi.dbo.machine_planning mp WITH (NOLOCK) ON mp.id = h.plan_id
                LEFT JOIN mi.dbo.Si_jobopen_man sm WITH (NOLOCK) ON sm.id = h.handwork_plan_id
                LEFT JOIN mi.dbo.Si_jobopen_packing sp WITH (NOLOCK) ON sp.id = h.packing_plan_id
                WHERE i.startTime >= '{today}' AND i.startTime < '{today + _dt.timedelta(days=1)}'""")[0]
            print(f"\n== time-sheet items today: {r['items']}, of which reach no job: {r['no_job']}")
        except Exception as e:
            print(f"\n== unmatched: error {str(e)[:80]}")


def main():
    today = _bangkok_today()
    monday = today - _dt.timedelta(days=today.weekday())
    catalogue()
    d = run("today", {"kind": "production", "keyword": None})
    run("yesterday", {"kind": "production", "keyword": None, "date_from": today - _dt.timedelta(days=1)})
    run("tomorrow", {"kind": "production", "keyword": None, "date_from": today + _dt.timedelta(days=1)})
    run("this week", {"kind": "production", "keyword": None, "date_from": monday,
                      "date_to": monday + _dt.timedelta(days=6)})
    run("today, keyword L444", {"kind": "production", "keyword": "L444"})
    if d:
        print("\n== sample jobs vs the single-job lookup")
        compare(d, today)
    unmatched(today)


main()

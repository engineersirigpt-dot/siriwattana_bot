# Read-only check of the team-scoped prices on the live data (2026-12-03): the scope of a
# team head, an AE and someone outside the sales teams; a search by AE name; the team's
# count against the whole. Prints kinds and COUNTS only — no names, no prices.
#
# Before deploying, put the new priced_jobs.py in front of it:
#   cat /tmp/priced_new.py /tmp/check_price_scope.py | docker exec -i siriwattana-backend-prod python - [AE name]
import datetime as _dt
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
if "scope_for" not in globals():
    from priced_jobs import _AE_VIEW, _SCOPES, _TEAM_HEADS, name_match, scope_for, search  # noqa: F401
import factory as _factory  # noqa: E402

NAME = _factory.safe_keyword(sys.argv[1] if len(sys.argv) > 1 else "ณัฐพร") or "ณัฐพร"


def main():
    today = _dt.date.today()
    nov = {"status": "approve", "date_from": _dt.date(2026, 11, 1), "date_to": _dt.date(2026, 11, 30)}
    with _factory.session() as s:
        head = s.run(f"SELECT TOP 1 manager_emp_id AS e FROM {_TEAM_HEADS} WITH (NOLOCK) "
                     "WHERE manager_emp_id IS NOT NULL ORDER BY team_id")
        ae = s.run(f"SELECT TOP 1 emp_id AS e FROM {_AE_VIEW} WITH (NOLOCK) WHERE {name_match('emp_name', NAME)}")
    for label, emp in (("a team head", head[0]["e"] if head else None), ("the AE asked about", ae[0]["e"] if ae else None),
                       ("someone outside the teams", "0000000")):
        _SCOPES.clear()
        t0 = time.time()
        try:
            sc = scope_for(str(emp or "").strip(), "user")
        except Exception as e:
            print(f"{label}: ERROR {str(e)[:100]}")
            continue
        kind = "every team" if sc.get("all") else (f"team(s) {len(sc.get('teams') or [])}, AEs {len(sc.get('sale_ids') or ())}"
                                                   if sc.get("member") else "no prices")
        print(f"{label}: {kind} ({time.time() - t0:.2f} s)")
        if sc.get("member"):
            t0 = time.time()
            team = search(dict(nov, sale_ids=sc["sale_ids"]))
            every = search(dict(nov, sale_ids=None))
            print(f"  November approved: team {team['count']} of {every['count']} in all ({time.time() - t0:.1f} s)")
            mine = search(dict(nov, sale_ids=sc["sale_ids"], mine_emp=sc.get("emp_id")))
            print(f"  ...of which the AE's own: {mine['count']}")
    for rng, label in ((nov, "November"), (dict(nov, date_from=today.replace(day=1), date_to=today), "this month")):
        t0 = time.time()
        d = search(dict(rng, keyword=NAME, sale_ids=None))
        print(f"search by AE name, {label}: {d['count']} approved ({time.time() - t0:.1f} s) · "
              f"rows with an AE name: {sum(1 for r in d['rows'] if r.get('ae_name'))} of {len(d['rows'])}")


main()

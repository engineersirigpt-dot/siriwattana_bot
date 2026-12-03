# Read-only check that the production lookup ("วันนี้มีงานไหนผลิตบ้าง") reaches the MI
# Production Dashboard API from the bot's container, how long it takes, and that its
# totals equal the dashboard's own summary. Nothing is written anywhere.
#
# Before deploying, put the new factory.py in front of it:
#   cat /tmp/factory_new.py /tmp/check_production.py | docker exec -i siriwattana-backend-prod python -
import datetime as _dt
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
if "production" not in globals():
    from factory import DASHBOARD_URL, _bangkok_today, dashboard_day, production  # noqa: F401


def main():
    today = _bangkok_today()
    print("dashboard:", DASHBOARD_URL)
    for label, p in (("today", {}), ("yesterday", {"date_from": today - _dt.timedelta(days=1)}),
                     ("tomorrow", {"date_from": today + _dt.timedelta(days=1)}),
                     ("today, day shift", {"shift": "day"}), ("today, L444", {"keyword": "L444"}),
                     ("this week", {"date_from": today - _dt.timedelta(days=today.weekday()),
                                    "date_to": today - _dt.timedelta(days=today.weekday()) + _dt.timedelta(days=6)})):
        t0 = time.time()
        try:
            d = production(dict(p, kind="production"))
        except Exception as e:
            print(f"== {label}: ERROR {type(e).__name__}: {str(e)[:120]}")
            continue
        t = d["total"]
        print(f"== {label}: {time.time() - t0:.2f} s · {len(d['rows'])} plans · plan {t['planTotal']:,.0f} · "
              f"produced {t['producedTotal']:,.0f} ({t['progressPct']}%) · waste {t['wasteTotal']:,.0f}")
    # the bot's totals for today vs the dashboard's own summary block
    raw = dashboard_day(today)
    s = raw.get("summary") or {}
    t = production({"kind": "production"})["total"]
    same = (round(t["planTotal"]) == round(s.get("planTotal") or 0)
            and round(t["producedTotal"]) == round(s.get("producedTotal") or 0)
            and round(t["wasteTotal"]) == round(s.get("wasteTotal") or 0))
    print(f"\ndashboard summary {s.get('planTotal')} / {s.get('producedTotal')} / {s.get('wasteTotal')} "
          f"vs bot {t['planTotal']:,.0f} / {t['producedTotal']:,.0f} / {t['wasteTotal']:,.0f} -> {'OK' if same else 'DIFF'}")
    names = [k for dep in raw.get("departments") or [] for m in dep.get("machines") or [] for k in ("ae", "workers")
             if k in m]
    print("names dropped:", "OK" if not names else f"FOUND {len(names)}")


main()

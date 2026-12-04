# Read-only: who MI's sales-team view (ESTIMATE.dbo.vw_ae_sale_team) puts in the team of the
# AE named, and why the bot counted 53 for it (2026-12-04). COUNTS only — no people's names.
#
#   docker exec -i siriwattana-backend-prod python - "<AE name>" < backend/check_team_members.py
import sys

sys.stdout.reconfigure(encoding="utf-8")
import factory  # noqa: E402
import priced_jobs as pj  # noqa: E402

NAME = factory.safe_keyword(sys.argv[1] if len(sys.argv) > 1 else "ณัฐพร") or "ณัฐพร"
V = pj._AE_VIEW

with factory.session() as s:
    me = s.run(f"SELECT emp_id, team_id, team_name, emp_status, user_group_id FROM {V} WITH (NOLOCK) "
               f"WHERE {pj.name_match('emp_name', NAME)}")
    print(f"rows for '{NAME}': {len(me)} · teams:",
          [(r['team_id'], r['team_name'], f"status {r['emp_status']}", f"group {r['user_group_id']}") for r in me])
    for team in sorted({r["team_id"] for r in me if r.get("team_id") is not None}):
        base = f"FROM {V} v WITH (NOLOCK) WHERE v.team_id = {int(team)}"
        print(f"\n== team {team}")
        print("  rows:", s.run(f"SELECT COUNT(*) AS n {base}")[0]["n"],
              "· different employees:", s.run(f"SELECT COUNT(DISTINCT v.emp_id) AS n {base}")[0]["n"])
        print("  by emp_status:", [(r["v"], r["n"]) for r in s.run(
            f"SELECT v.emp_status AS v, COUNT(DISTINCT v.emp_id) AS n {base} GROUP BY v.emp_status")])
        print("  by user_group_id:", [(r["v"], r["n"]) for r in s.run(
            f"SELECT v.user_group_id AS v, COUNT(DISTINCT v.emp_id) AS n {base} GROUP BY v.user_group_id")])
        print("  also listed in another team:", s.run(
            f"SELECT COUNT(DISTINCT v.emp_id) AS n {base} AND EXISTS (SELECT 1 FROM {V} w WITH (NOLOCK) "
            "WHERE w.emp_id = v.emp_id AND w.team_id <> v.team_id)")[0]["n"])
        print("  with an approved estimate in 2026 (as its AE):", s.run(
            f"SELECT COUNT(DISTINCT v.emp_id) AS n {base} AND EXISTS (SELECT 1 FROM {pj._LIST} l WITH (NOLOCK) "
            "WHERE l.sale_id COLLATE DATABASE_DEFAULT = v.emp_id COLLATE DATABASE_DEFAULT AND l.status_id = 3 "
            "AND l.estimate_date >= '2026-01-01')")[0]["n"])
        active = s.run(f"""SELECT COUNT(DISTINCT v.emp_id) AS n {base} AND v.emp_status = 1 AND (
                EXISTS (SELECT 1 FROM {pj._LIST} l WITH (NOLOCK) WHERE l.sale_id COLLATE DATABASE_DEFAULT
                        = v.emp_id COLLATE DATABASE_DEFAULT AND l.created >= DATEADD(day, -{pj.ACTIVE_DAYS}, GETDATE()))
             OR EXISTS (SELECT 1 FROM {pj._MI2_RFQ} r WITH (NOLOCK) WHERE r.ae_emp_id COLLATE DATABASE_DEFAULT
                        = v.emp_id COLLATE DATABASE_DEFAULT AND r.created_at >= DATEADD(day, -{pj.ACTIVE_DAYS}, GETDATE())))""")
        print(f"  can see the team's prices (working + AE of an estimate in {pj.ACTIVE_DAYS} days):", active[0]["n"])
        print("  heads of this team (vw_team_sale):", s.run(
            f"SELECT COUNT(*) AS n FROM {pj._TEAM_HEADS} WITH (NOLOCK) WHERE team_id = {int(team)}")[0]["n"])
    print("\n== whole view: rows", s.run(f"SELECT COUNT(*) AS n FROM {V} WITH (NOLOCK)")[0]["n"],
          "· teams", [(r["team_id"], r["n"]) for r in s.run(
              f"SELECT team_id, COUNT(DISTINCT emp_id) AS n FROM {V} WITH (NOLOCK) GROUP BY team_id ORDER BY team_id")])

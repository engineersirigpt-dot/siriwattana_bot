# Read-only check for searching estimates by AE and scoping prices to the AE's team
# (2026-12-03). ESTIMATE.tb_rfq_list has sale_id (the AE, indexed); the catalogue has
# views named *ae_sale_team* / *team_sale*. This prints their column NAMES, row COUNTS and
# how many recent approved estimates they cover — no names of people, no row values.
#
#   docker exec -i siriwattana-backend-prod python - < backend/check_ae_teams.py
import sys

sys.stdout.reconfigure(encoding="utf-8")
from factory import session  # noqa: E402

DBS = ("ESTIMATE", "MI2_CRM", "MI2", "MI2_ESTIMATE", "mi", "MI2_PLANNING")
APPROVED_2026 = ("FROM ESTIMATE.dbo.tb_rfq_list l WITH (NOLOCK) WHERE l.status_id = 3 "
                 "AND l.estimate_date >= '2026-01-01'")


def one(s, sql, key="n"):
    try:
        return s.run(sql)[0][key]
    except Exception as e:
        return f"error {str(e)[:60]}"


def main():
    with session() as s:
        print("== ESTIMATE.tb_rfq_list, approved in 2026:")
        print("  rows:", one(s, f"SELECT COUNT(*) AS n {APPROVED_2026}"))
        for c in ("sale_id", "estimator_id", "created_by"):
            print(f"  {c}: filled {one(s, f'SELECT COUNT({c}) AS n {APPROVED_2026}')}, "
                  f"distinct {one(s, f'SELECT COUNT(DISTINCT {c}) AS n {APPROVED_2026}')}")
        r = s.run(f"""SELECT LEN(l.sale_id) AS len, ISNUMERIC(l.sale_id) AS num, COUNT(*) AS n {APPROVED_2026}
            GROUP BY LEN(l.sale_id), ISNUMERIC(l.sale_id) ORDER BY COUNT(*) DESC""")
        print("  sale_id format (length, numeric, rows):", [(x["len"], x["num"], x["n"]) for x in r[:6]])

        views = []
        for db in DBS:
            try:
                for v in s.run(f"""SELECT TABLE_NAME AS t FROM {db}.INFORMATION_SCHEMA.TABLES
                        WHERE LOWER(TABLE_NAME) LIKE '%sale%team%' OR LOWER(TABLE_NAME) LIKE '%team%sale%'
                           OR LOWER(TABLE_NAME) LIKE '%ae%team%' OR LOWER(TABLE_NAME) LIKE '%sale%man%'
                           OR LOWER(TABLE_NAME) IN ('tb_sale', 'tm_sale', 'tb_ae', 'tm_ae', 'tb_team', 'tm_team')"""):
                    views.append((db, v["t"]))
            except Exception as e:
                print(f"{db}: error {str(e)[:60]}")
        for db, t in views:
            cols = s.run(f"""SELECT COLUMN_NAME AS c, DATA_TYPE AS d FROM {db}.INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_NAME = '{t}' ORDER BY ORDINAL_POSITION""")
            names = [c["c"] for c in cols]
            print(f"\n== {db}.dbo.{t}: rows {one(s, f'SELECT COUNT(*) AS n FROM {db}.dbo.[{t}] WITH (NOLOCK)')}")
            print("  columns:", ", ".join(f"{c['c']} {c['d']}" for c in cols))
            for c in names:
                low = c.lower()
                if "team" in low or low.endswith("id") or "code" in low:
                    print(f"  {c}: distinct {one(s, f'SELECT COUNT(DISTINCT [{c}]) AS n FROM {db}.dbo.[{t}] WITH (NOLOCK)')}")
            # how many 2026 approved estimates find their AE in this view
            for c in names:
                low = c.lower()
                if low in ("sale_id", "emp_id", "ae_id", "saleid", "empid", "user_id", "sale_code", "emp_code"):
                    hit = one(s, f"""SELECT COUNT(*) AS n {APPROVED_2026} AND EXISTS (SELECT 1 FROM {db}.dbo.[{t}] v
                        WHERE CONVERT(varchar(20), v.[{c}]) COLLATE DATABASE_DEFAULT = l.sale_id COLLATE DATABASE_DEFAULT)""")
                    print(f"  2026 approved estimates whose sale_id is in {t}.{c}: {hit}")
            # can a name typed in a question be found? (a count, no names printed)
            for c in names:
                if "name" in c.lower():
                    print(f"  rows whose {c} contains 'ณัฐพร': "
                          f"{one(s, f'SELECT COUNT(*) AS n FROM {db}.dbo.[{t}] WITH (NOLOCK) WHERE [{c}] LIKE N' + chr(39) + '%ณัฐพร%' + chr(39))}")
        if not views:
            print("\n(no sale-team table or view found)")
        # the new estimate system: who the AE is there
        cols = s.run("""SELECT COLUMN_NAME AS c FROM MI2_ESTIMATE.INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = 'tb_rfq'
            AND (LOWER(COLUMN_NAME) LIKE 'ae%' OR LOWER(COLUMN_NAME) LIKE '%sale%' OR LOWER(COLUMN_NAME) LIKE '%team%')""")
        print("\n== MI2_ESTIMATE.tb_rfq AE columns:", ", ".join(c["c"] for c in cols) or "-")


main()

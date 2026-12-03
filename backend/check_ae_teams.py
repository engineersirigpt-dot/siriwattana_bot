# Read-only catalogue check for team-scoped prices (2026-12-03): where does MI say which
# AE team an estimate belongs to, and which team a signed-in user is in? Prints table and
# column NAMES and COUNTS only — no names of people, no row values.
#
#   docker exec -i siriwattana-backend-prod python - < backend/check_ae_teams.py
import sys

sys.stdout.reconfigure(encoding="utf-8")
from factory import session  # noqa: E402

LIKE = ("team", "sale", "dept", "depart", "position", "group", "role", "section", "division", "emp", "ae")


def cols_like(s, db: str, table_filter: str = "") -> None:
    words = " OR ".join(f"LOWER(c.COLUMN_NAME) LIKE '%{w}%'" for w in LIKE if w != "ae")
    words += " OR LOWER(c.COLUMN_NAME) LIKE 'ae%' OR LOWER(c.COLUMN_NAME) LIKE '%[_]ae%'"
    try:
        rows = s.run(f"""SELECT c.TABLE_NAME AS t, c.COLUMN_NAME AS c, c.DATA_TYPE AS d
            FROM {db}.INFORMATION_SCHEMA.COLUMNS c WHERE ({words}) {table_filter}
            ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION""")
    except Exception as e:
        print(f"{db}: error {str(e)[:80]}")
        return
    by: dict[str, list[str]] = {}
    for r in rows:
        by.setdefault(r["t"], []).append(f"{r['c']} {r['d']}")
    print(f"\n== {db}: {len(by)} tables with team/AE/sale/emp/dept-like columns")
    for t, cs in list(by.items())[:60]:
        print(f"  {t}: {', '.join(cs)[:300]}")


def all_cols(s, db: str, table: str) -> None:
    try:
        rows = s.run(f"""SELECT COLUMN_NAME AS c, DATA_TYPE AS d FROM {db}.INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_NAME = '{table}' ORDER BY ORDINAL_POSITION""")
        print(f"\n== {db}.{table}: " + ", ".join(f"{r['c']} {r['d']}" for r in rows))
    except Exception as e:
        print(f"\n== {db}.{table}: error {str(e)[:80]}")


def fill(s, db: str, table: str, cols: list[str], where: str = "") -> None:
    """How full each column is and how many different values it has — counts only."""
    for c in cols:
        try:
            r = s.run(f"""SELECT COUNT(*) AS n, COUNT({c}) AS filled, COUNT(DISTINCT {c}) AS distinct_values
                FROM {db}.dbo.{table} WITH (NOLOCK) {where}""")[0]
            print(f"  {table}.{c}: rows {r['n']}, filled {r['filled']}, distinct {r['distinct_values']}")
        except Exception as e:
            print(f"  {table}.{c}: error {str(e)[:60]}")


def main():
    with session() as s:
        for db in ("ESTIMATE", "MI2_ESTIMATE", "MI2_CRM", "MI2"):
            cols_like(s, db)
        cols_like(s, "mi", "AND (LOWER(c.TABLE_NAME) LIKE '%team%' OR LOWER(c.TABLE_NAME) LIKE '%sale%' "
                           "OR LOWER(c.TABLE_NAME) LIKE '%ae%' OR c.TABLE_NAME IN ('mi', 'customer'))")
        all_cols(s, "ESTIMATE", "tb_rfq_list")
        all_cols(s, "MI2_ESTIMATE", "tb_rfq")
        # estimates since 2026: how many say who the AE / team is
        rfq_cols = [r["c"] for r in s.run("""SELECT COLUMN_NAME AS c FROM ESTIMATE.INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_NAME = 'tb_rfq_list' AND (LOWER(COLUMN_NAME) LIKE '%team%' OR LOWER(COLUMN_NAME) LIKE '%sale%'
              OR LOWER(COLUMN_NAME) LIKE '%emp%' OR LOWER(COLUMN_NAME) LIKE 'ae%' OR LOWER(COLUMN_NAME) LIKE '%[_]ae%'
              OR LOWER(COLUMN_NAME) LIKE '%user%' OR LOWER(COLUMN_NAME) LIKE '%create%by%')""")]
        print("\n== fill of ESTIMATE.tb_rfq_list (created 2026):")
        fill(s, "ESTIMATE", "tb_rfq_list", rfq_cols, "WHERE created >= '2026-01-01'")
        mi2_cols = [r["c"] for r in s.run("""SELECT COLUMN_NAME AS c FROM MI2_ESTIMATE.INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_NAME = 'tb_rfq' AND (LOWER(COLUMN_NAME) LIKE '%team%' OR LOWER(COLUMN_NAME) LIKE '%sale%'
              OR LOWER(COLUMN_NAME) LIKE '%emp%' OR LOWER(COLUMN_NAME) LIKE 'ae%' OR LOWER(COLUMN_NAME) LIKE '%[_]ae%'
              OR LOWER(COLUMN_NAME) LIKE '%user%' OR LOWER(COLUMN_NAME) LIKE '%create%by%')""")]
        print("\n== fill of MI2_ESTIMATE.tb_rfq:")
        fill(s, "MI2_ESTIMATE", "tb_rfq", mi2_cols)
    # the login database is on the MI login server, not .19
    try:
        import pymssql

        import mi_auth as m
        conn = pymssql.connect(server=m.MI_DB_SERVER, port=m.MI_DB_PORT, user=m.MI_DB_USER, password=m.MI_DB_PASSWORD,
                               database=m.MI_DB_NAME, timeout=20, login_timeout=20)
        cur = conn.cursor(as_dict=True)
        cur.execute("""SELECT TABLE_NAME AS t, COLUMN_NAME AS c, DATA_TYPE AS d FROM INFORMATION_SCHEMA.COLUMNS
            ORDER BY TABLE_NAME, ORDINAL_POSITION""")
        by: dict[str, list[str]] = {}
        for r in cur.fetchall():
            by.setdefault(r["t"], []).append(f"{r['c']} {r['d']}")
        print(f"\n== login DB ({m.MI_DB_NAME}): {len(by)} tables/views")
        for t, cs in by.items():
            print(f"  {t}: {', '.join(cs)[:400]}")
        conn.close()
    except Exception as e:
        print(f"\n== login DB: error {str(e)[:100]}")


main()

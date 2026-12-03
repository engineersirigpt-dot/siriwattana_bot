# Read-only: which table holds the quotations of the "Commercial" app (192.168.200.20:4030)?
# Candidates: mi.dbo.mi_quotation (560 approved in Nov 2026), MI2.dbo.tb_quotation. Compares
# them with the AI Estimate quotations (MI2_ESTIMATE.tb_quotation) — COUNTS and number
# PREFIXES only; no names, no amounts, no contact columns.
#
#   docker exec -i siriwattana-backend-prod python - "<AE name>" < backend/check_commercial_quotes.py
import sys

sys.stdout.reconfigure(encoding="utf-8")
import factory  # noqa: E402
import priced_jobs as pj  # noqa: E402

NAME = factory.safe_keyword(sys.argv[1] if len(sys.argv) > 1 else "ณัฐพร") or "ณัฐพร"
NOV = "'2026-11-01'", "'2026-12-01'"


def one(s, sql, key="n"):
    try:
        r = s.run(sql)
        return r[0][key] if r else 0
    except Exception as e:
        return f"error {str(e)[:70]}"


def rows(s, sql):
    try:
        return s.run(sql)
    except Exception as e:
        print(f"  error {str(e)[:90]}")
        return []


with factory.session() as s:
    old = "mi.dbo.mi_quotation"
    print("== mi.dbo.mi_quotation (MI), approved (approveStatus 3) with issue_date in Nov 2026")
    base = f"FROM {old} m WITH (NOLOCK) WHERE m.approveStatus = 3 AND m.issue_date >= {NOV[0]} AND m.issue_date < {NOV[1]}"
    print("  rows:", one(s, f"SELECT COUNT(*) AS n {base}"),
          "· distinct quotation_id:", one(s, f"SELECT COUNT(DISTINCT m.quotation_id) AS n {base}"))
    print("  number prefixes:", [(r["p"], r["n"]) for r in rows(s, f"SELECT LEFT(m.quotation_id, 4) AS p, COUNT(*) AS n "
                                                                    f"{base} GROUP BY LEFT(m.quotation_id, 4) ORDER BY COUNT(*) DESC")][:8])
    print("  RFQ_id prefixes:", [(r["p"], r["n"]) for r in rows(s, f"SELECT LEFT(m.RFQ_id, 3) AS p, COUNT(*) AS n "
                                                                  f"{base} GROUP BY LEFT(m.RFQ_id, 3) ORDER BY COUNT(*) DESC")][:8])
    print("  transfer_mi2 values:", [(r["v"], r["n"]) for r in rows(s, f"SELECT m.transfer_mi2 AS v, COUNT(*) AS n "
                                                                      f"{base} GROUP BY m.transfer_mi2")])
    print("  also in AI Estimate quotations (same quotation_id):",
          one(s, f"SELECT COUNT(*) AS n {base} AND EXISTS (SELECT 1 FROM {pj._MI2_QUOTE} q WITH (NOLOCK) "
                 "WHERE q.quotation_id COLLATE DATABASE_DEFAULT = m.quotation_id COLLATE DATABASE_DEFAULT)"))
    print("  their estimate is in the old list (RFQ_id = tb_rfq_list.job_id):",
          one(s, f"SELECT COUNT(*) AS n {base} AND EXISTS (SELECT 1 FROM {pj._LIST} l WITH (NOLOCK) "
                 "WHERE l.job_id COLLATE DATABASE_DEFAULT = m.RFQ_id COLLATE DATABASE_DEFAULT)"))
    print(f"  ae_name matches '{NAME}':", one(s, f"SELECT COUNT(*) AS n {base} AND {pj.name_match('m.ae_name', NAME)}"))
    print(f"  ...or its estimate's AE (sale_id) is '{NAME}':",
          one(s, f"SELECT COUNT(*) AS n {base} AND EXISTS (SELECT 1 FROM {pj._LIST} l WITH (NOLOCK) "
                 f"JOIN {pj._AE_VIEW} v WITH (NOLOCK) ON v.emp_id COLLATE DATABASE_DEFAULT = l.sale_id COLLATE DATABASE_DEFAULT "
                 f"WHERE l.job_id COLLATE DATABASE_DEFAULT = m.RFQ_id COLLATE DATABASE_DEFAULT "
                 f"AND {pj.name_match('v.emp_name', NAME)})"))
    print("  latest issue_date / create_time:", rows(s, f"SELECT MAX(issue_date) AS a, MAX(create_time) AS b FROM {old} WITH (NOLOCK)"))

    print("\n== MI2.dbo.tb_quotation")
    print("  rows:", one(s, "SELECT COUNT(*) AS n FROM MI2.dbo.tb_quotation WITH (NOLOCK)"),
          "· latest created / issued:", rows(s, "SELECT MAX(created) AS a, MAX(issued_date) AS b FROM MI2.dbo.tb_quotation WITH (NOLOCK)"))

    print("\n== AI Estimate quotations (MI2_ESTIMATE.tb_quotation), approved in Nov 2026")
    print("  number prefixes:", [(r["p"], r["n"]) for r in rows(s, f"""SELECT LEFT(q.quotation_id, 4) AS p, COUNT(*) AS n
        FROM {pj._MI2_QUOTE} q WITH (NOLOCK) WHERE q.status = 'approve' AND q.approved_at >= {NOV[0]}
        AND q.approved_at < {NOV[1]} AND ISNULL(q.is_deleted, 0) = 0 GROUP BY LEFT(q.quotation_id, 4)""")])

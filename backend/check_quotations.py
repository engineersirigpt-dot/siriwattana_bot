# Read-only check of the QUOTATIONS (เลข QE…, the "Quotations" menu) — not estimates (E…).
# 2026-12-03: "ใบเสนอราคา" was counted as approved estimates; they are separate documents.
# Prints column NAMES and COUNTS only — no names of people, no amounts.
#
#   docker exec -i siriwattana-backend-prod python - "<AE name>" < backend/check_quotations.py
import sys

sys.stdout.reconfigure(encoding="utf-8")
import factory  # noqa: E402
import priced_jobs as pj  # noqa: E402

NAME = factory.safe_keyword(sys.argv[1] if len(sys.argv) > 1 else "ณัฐพร") or "ณัฐพร"
TABLES = [("MI2_ESTIMATE", "tb_quotation"), ("MI2", "tb_quotation"), ("mi", "mi_quotation")]
PERSONAL = ("contact", "tel", "mobile", "email", "address", "phone", "fax")


def run(s, sql):
    try:
        return s.run(sql)
    except Exception as e:
        print(f"  error {str(e)[:90]}")
        return []


with factory.session() as s:
    for db, t in TABLES:
        cols = run(s, f"SELECT COLUMN_NAME AS c, DATA_TYPE AS d FROM {db}.INFORMATION_SCHEMA.COLUMNS "
                      f"WHERE TABLE_NAME = '{t}' ORDER BY ORDINAL_POSITION")
        names = [c["c"] for c in cols]
        print(f"\n== {db}.dbo.{t}: {len(names)} columns")
        print("  " + ", ".join(f"{c['c']} {c['d']}" for c in cols)[:1500])
        if not names:
            continue
        low = {n.lower(): n for n in names}
        date = next((low[k] for k in ("issue_date", "approved_at", "created_at", "quotation_date", "qt_date",
                                      "createdate", "create_date", "created") if k in low), None)
        status = next((low[k] for k in ("status", "status_label", "approvestatus", "approve_status") if k in low), None)
        deleted = "ISNULL(is_deleted, 0) = 0" if "is_deleted" in low else "1 = 1"
        print(f"  date column used: {date} · status column used: {status}")
        if date and status:
            rows = run(s, f"""SELECT CONVERT(varchar(7), [{date}], 120) AS m, CONVERT(nvarchar(40), [{status}]) AS st,
                    COUNT(*) AS n FROM {db}.dbo.[{t}] WITH (NOLOCK) WHERE {deleted} AND [{date}] >= '2026-06-01'
                    GROUP BY CONVERT(varchar(7), [{date}], 120), CONVERT(nvarchar(40), [{status}])
                    ORDER BY CONVERT(varchar(7), [{date}], 120)""")
            by = {}
            for r in rows:
                by.setdefault(r["m"], []).append(f"{r['st']} {r['n']}")
            for m, parts in by.items():
                print(f"  {m}: " + ", ".join(parts))
        # how a quotation finds its AE: its own column, or the estimate it came from
        ae_cols = [n for n in names if any(w in n.lower() for w in ("ae", "sale", "emp", "team", "created_by"))
                   and not any(w in n.lower() for w in PERSONAL)]
        print("  AE-like columns:", ", ".join(ae_cols) or "-")
        if "doc_id" in low and db == "MI2_ESTIMATE":
            n = run(s, f"""SELECT COUNT(*) AS n FROM {db}.dbo.[{t}] q WITH (NOLOCK)
                    WHERE {deleted.replace('is_deleted', 'q.is_deleted')}
                    AND EXISTS (SELECT 1 FROM {pj._MI2_RFQ} r WITH (NOLOCK) WHERE r.doc_id = q.doc_id)""")
            print(f"  quotations whose estimate is in MI2 tb_rfq: {n[0]['n'] if n else '?'}")
            for month in ("2026-11", "2026-12"):
                if date:
                    got = run(s, f"""SELECT COUNT(*) AS n FROM {db}.dbo.[{t}] q WITH (NOLOCK)
                        JOIN {pj._MI2_RFQ} r WITH (NOLOCK) ON r.doc_id = q.doc_id
                        WHERE {deleted.replace('is_deleted', 'q.is_deleted')}
                          AND CONVERT(varchar(7), q.[{date}], 120) = '{month}'
                          AND {pj.name_match('r.ae_emp_name', NAME)}""")
                    print(f"  {month}: quotations of the AE asked about (all statuses): {got[0]['n'] if got else '?'}")

# the bot's own quotation query (after deploy): approved quotations of the AE asked about
if hasattr(pj, "search_quotations"):
    import datetime as _dt

    for first, last in ((_dt.date(2026, 11, 1), _dt.date(2026, 11, 30)), (_dt.date(2026, 12, 1), _dt.date(2026, 12, 31))):
        try:
            d = pj.search_quotations({"status": "approve", "date_from": first, "date_to": last, "keyword": NAME,
                                      "sale_ids": None})
            print(f"\nbot query, approved quotations of '{NAME}' {first:%Y-%m}: {d['count']} · "
                  + ", ".join(str(r.get("quotation_id")) for r in d["rows"][:10]))
        except Exception as e:
            print(f"\nbot query {first:%Y-%m}: ERROR {str(e)[:150]}")

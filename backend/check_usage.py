# Read-only and free: who used the bot in a month (default: this month, Bangkok time).
# Every user, no top-N: questions, active days, first and last day, what the questions were
# about; plus the last three months side by side and the month week by week.
# Counts and employee ids only — no question text.
#
#   docker exec -i siriwattana-backend-prod python - [YYYY-MM] < backend/check_usage.py
import datetime as dt
import sys
from collections import defaultdict

sys.stdout.reconfigure(encoding="utf-8")
from db_pg import get_pg_conn  # noqa: E402

KIND = {  # chat_history.source → what the question was
    "llm": "แชททั่วไป", "llm-calc": "คำนวณ", "calc": "คำนวณ", "rag": "ฐานความรู้", "rag-calc": "ฐานความรู้",
    "brain": "เอกสารส่วนกลาง", "brain-calc": "เอกสารส่วนกลาง", "files": "ไฟล์/รูป", "url": "ลิงก์", "web": "ค้นเว็บ",
    "agent": "ค้นเว็บ/agent", "factory": "ข้อมูล MI", "factory_job": "ข้อมูล MI (เลขงาน)", "linsip": "ข้อมูล MI (WI)",
    "priced_jobs": "ใบประเมิน/ใบเสนอราคา", "priced_jobs_locked": "ใบประเมิน/ใบเสนอราคา (ไม่มีสิทธิ์)",
    "image_gen": "สร้างรูป", "image_edit": "แก้รูป", "translate_job": "แปลเอกสาร", "blocked": "ถูกบล็อก (ข้อมูลลับ)",
    "image_blocked": "ถูกบล็อก (รูป)",
}


def kind(source: str) -> str:
    if source in KIND:
        return KIND[source]
    if source.endswith(("_error", "_limit")) or source == "stopped":
        return "ไม่สำเร็จ/ถึงโควตา/กดหยุด"
    return source


def month_start(d: dt.date) -> dt.date:
    return d.replace(day=1)


def add_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.month - 1 + n, 12)
    return dt.date(d.year + y, m + 1, 1)


if __name__ == "__main__":
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=7))).date()
    start = dt.date.fromisoformat(sys.argv[1] + "-01") if len(sys.argv) > 1 else month_start(today)
    end = add_months(start, 1)
    bkk = "(h.asked_at AT TIME ZONE 'Asia/Bangkok')"
    in_month = f"NOT h.is_forked AND {bkk} >= %(s)s AND {bkk} < %(e)s"
    with get_pg_conn() as conn, conn.cursor() as cur:
        print(f"== {start:%Y-%m} (ถึงวันที่ {min(today, end - dt.timedelta(days=1))}) เทียบ 2 เดือนก่อน")
        print(f"{'เดือน':<8} {'คำถาม':>6} {'คนที่ถาม':>8} {'user ใหม่':>9}")
        for i in (-2, -1, 0):
            s, e = add_months(start, i), add_months(start, i + 1)
            cur.execute(f"SELECT count(*), count(DISTINCT h.user_id) FROM chat_history h WHERE {in_month}", {"s": s, "e": e})
            q, users = cur.fetchone()
            cur.execute("SELECT count(*) FROM users WHERE (created_at AT TIME ZONE 'Asia/Bangkok') >= %(s)s "
                        "AND (created_at AT TIME ZONE 'Asia/Bangkok') < %(e)s", {"s": s, "e": e})
            print(f"{s:%Y-%m}  {q:>6} {users:>8} {cur.fetchone()[0]:>9}")

        print("\n== รายสัปดาห์ (เริ่มวันจันทร์)")
        cur.execute(f"SELECT date_trunc('week', {bkk})::date, count(*), count(DISTINCT h.user_id) FROM chat_history h "
                    f"WHERE {in_month} GROUP BY 1 ORDER BY 1", {"s": start, "e": end})
        for wk, q, users in cur.fetchall():
            print(f"  สัปดาห์ {wk}: {q:>5} คำถาม · {users:>3} คน")

        cur.execute(f"SELECT u.username, h.source, count(*) FROM chat_history h JOIN users u ON u.id = h.user_id "
                    f"WHERE {in_month} GROUP BY 1, 2", {"s": start, "e": end})
        kinds: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for username, source, n in cur.fetchall():
            kinds[username][kind(source or "-")] += n
        cur.execute(
            f"""SELECT u.username, u.role, u.is_disabled,
                       (u.created_at AT TIME ZONE 'Asia/Bangkok')::date,
                       count(h.id), count(DISTINCT {bkk}::date), min({bkk})::date, max({bkk})::date
                FROM users u LEFT JOIN chat_history h ON h.user_id = u.id AND {in_month}
                GROUP BY u.id
                HAVING count(h.id) > 0 OR ((u.created_at AT TIME ZONE 'Asia/Bangkok') >= %(s)s
                                           AND (u.created_at AT TIME ZONE 'Asia/Bangkok') < %(e)s)
                ORDER BY count(h.id) DESC, u.username""", {"s": start, "e": end})
        rows = cur.fetchall()
        print(f"\n== ทุกคนที่ใช้ในเดือนนี้ หรือเข้าระบบครั้งแรกในเดือนนี้: {len(rows)} คน")
        for username, role, disabled, created, q, days, first, last in rows:
            tags = [t for t, on in (("admin", role == "admin"), ("ปิดบัญชี", disabled),
                                    (f"เข้าครั้งแรก {created}", start <= created < end)) if on]
            what = ", ".join(f"{k} {n}" for k, n in sorted(kinds[username].items(), key=lambda x: -x[1]))
            when = f"{days} วัน · {first} ถึง {last}" if q else "ยังไม่ได้ถาม"
            print(f"  {username:<10} {q:>4} คำถาม · {when}{' · ' + ' · '.join(tags) if tags else ''}")
            if what:
                print(f"  {'':<10} {what}")

        cur.execute(f"SELECT h.source, count(*) FROM chat_history h WHERE {in_month} GROUP BY 1", {"s": start, "e": end})
        total: dict[str, int] = defaultdict(int)
        for source, n in cur.fetchall():
            total[kind(source or "-")] += n
        print("\n== ทั้งเดือน แยกตามเรื่องที่ถาม")
        for k, n in sorted(total.items(), key=lambda x: -x[1]):
            print(f"  {k:<36} {n:>5}")
        print("\nหมายเหตุ: นับจากประวัติแชท (คำถามที่ระบบล่มก่อนบันทึก เช่น 11–16 ธ.ค. ตอนแนบรูป จะไม่อยู่ในนี้)")

"""Live factory data from the MI job system — read-only.

The live MI databases are on 192.168.5.19 (mi, QC_MASTER, MAINTENANCE_MACHINE).
The SiriGPT MI account reaches them through the linked server that the MI
login server (MI_DB_SERVER, 192.168.5.10) already has, so every query here is
wrapped in OPENQUERY and runs ON .19. Once IT gives SiriGPT its own read-only
account on .19, set FACTORY_DB_SERVER (+ _USER/_PASSWORD) to query it directly.

Six lookups (owner request 2026-11-17, everyone may ask):
  1. job status, 2. delivery, 3. production — job_overview(job no.)
  4. due soon / overdue — due_jobs()
  5. machine repairs — repairs()
  6. QC — qc_overview() (+ per job inside job_overview)

Rules: fixed SELECTs only; every value put into SQL is validated or reduced to
a safe character set first (OPENQUERY takes no parameters); lookups use an
indexed column or a bounded id range; NOLOCK reads never block MI users. Never
selected: people's names/ids, contacts, addresses, wages, prices.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from functools import lru_cache

FACTORY_MODE = os.getenv("FACTORY_MODE", "on").strip().lower()
FACTORY_LINK = os.getenv("FACTORY_LINK", "192.168.5.19").strip()
FACTORY_DB_SERVER = os.getenv("FACTORY_DB_SERVER", "").strip()
_DB_TIMEOUT = 20
MAX_ROWS = 40

if not re.fullmatch(r"[A-Za-z0-9._\-]{1,64}", FACTORY_LINK):
    FACTORY_LINK = "192.168.5.19"

# J82602753 · 26110209 · 26110096-1
JOB_J_RE = re.compile(r"\bJ\d{8}(?:-\d{1,2})?\b", re.IGNORECASE)
_JOB_NUM_RE = re.compile(r"(?:งาน|จ๊อบ|จ็อบ|job\s*(?:id|no\.?)?|เลขที่งาน|เลขงาน)\s*[:#]?\s*(2\d{7}(?:-\d{1,2})?)\b",
                         re.IGNORECASE)
JOB_FOLLOWUP_RE = re.compile(
    r"งานนี้|งานนั้น|จ๊อบนี้|job\s*นี้|ถึงไหน|สถานะ|status|ผลิต|พิมพ์|ส่งของ|ส่งแล้ว|ส่งไป|ส่งครบ|ค้างส่ง|"
    r"เหลือ|ปิดงาน|เสร็จ|กำหนด|due|qc|คิวซี|ตรวจ|พาเลท|pallet|ยอด|เครื่อง|แผน|ลูกค้า|เมื่อไหร่|วันไหน",
    re.IGNORECASE,
)
# non-job questions that may be for due dates / repairs / QC (the AI planner decides)
OPS_TRIGGER_RE = re.compile(
    r"กำหนดส่ง|ครบกำหนด|ถึงกำหนด|เลยกำหนด|เกินกำหนด|ส่งไม่ทัน|ต้องส่ง|งานค้างส่ง|ค้างส่ง|"
    r"แจ้งซ่อม|ใบซ่อม|ใบแจ้งซ่อม|ซ่อม|เครื่องเสีย|เครื่องพัง|เครื่องจักร.{0,10}(เสีย|ปัญหา)|"
    r"\bqc\b|คิวซี|ตรวจคุณภาพ|ปัญหาคุณภาพ|งานเสีย|ของเสีย|ตีกลับ|\breject|"
    # a customer's jobs: "งานของลูกค้า X ถึงไหนบ้าง", "ลูกค้า X มีงานค้างอะไรบ้าง", "งาน Weber เป็นยังไง"
    # — not every "งานของ…" ("สรุปงานของฉัน"): each match costs a planner call
    r"งาน(?:ของ)?\s*ลูกค้า|ลูกค้า.{0,40}(?:งาน|ถึงไหน|ค้าง|สถานะ)|งานของ\s*(?:บริษัท|บ\.|ทาง|[A-Za-z])|"
    r"งาน\s*[A-Za-z].{1,30}(?:ถึงไหน|ค้าง|สถานะ|เป็นยังไง|เป็นไง)|"
    # production by day / the machine plan: "วันนี้มีงานไหนผลิตบ้าง", "พรุ่งนี้มีแผนผลิตอะไร"
    r"(?:วันนี้|เมื่อวาน|พรุ่งนี้|มะรืน|สัปดาห์|อาทิตย์|เดือนนี้|ตอนนี้|เช้านี้|เมื่อคืน|กะ).{0,25}"
    r"(?:ผลิต|เดินเครื่อง|เดินงาน|รันงาน|พิมพ์งาน)|(?:ผลิต|เดินเครื่อง|เดินงาน).{0,25}"
    r"(?:วันนี้|เมื่อวาน|พรุ่งนี้|อะไรบ้าง|งานไหน|กี่งาน)|แผนผลิต|แผนการผลิต|แผนเครื่อง|คิวเครื่อง|ยอดผลิต|"
    r"ผลิตได้|เครื่อง(?:ไหน)?(?:ที่)?หยุด|หยุดเครื่อง|dashboard|แดชบอร์ด|"
    # jobs opened: "JOB ที่ถูกเปิดเมื่อวันที่ 2 ธันวา มีกี่ job" went to the plain AI (prod 2026-12-04)
    r"(?:งาน|job|จ๊อบ).{0,20}(?:เปิด|สร้าง)|(?:เปิด|สร้าง)(?:งาน|job|จ๊อบ)|เปิดใหม่",
    re.IGNORECASE,
)

# Stages of a machine repair ticket, checked on the live data (2026-11-19):
# ma_status 1 = repaired (every one has ma_complete_date), 2 = cancelled (82 of the
# 94 in 90 days say "ยกเลิก" in their notes, 18 "ซ้ำ"), 0 = not finished — which also
# keeps the tickets a head REJECTED (approve_status 2, ~1,900 since 2014): those are
# not open work. An open ticket waits for approval, is approved and waits for a
# technician (assign_status 0), or has one (assign_status 1).
REPAIR_STAGE_SQL = ("CASE WHEN r.ma_status = 1 THEN 'done' WHEN r.ma_status = 2 THEN 'cancelled' "
                    "WHEN r.approve_status = 2 THEN 'rejected' "
                    "WHEN ISNULL(r.approve_status, 0) = 0 THEN 'wait_approve' "
                    "WHEN r.approve_status = 1 AND ISNULL(r.assign_status, 0) = 0 THEN 'wait_assign' "
                    "WHEN r.approve_status = 1 THEN 'assigned' ELSE 'other_open' END")
REPAIR_STAGE = {"wait_approve": "รออนุมัติ", "wait_assign": "อนุมัติแล้ว รอมอบหมายช่าง",
                "assigned": "มอบหมายช่างแล้ว (กำลังดำเนินการ)", "other_open": "อยู่ระหว่างดำเนินการ",
                "rejected": "ไม่อนุมัติ", "done": "ซ่อมเสร็จแล้ว", "cancelled": "ยกเลิก"}
OPEN_STAGES = ("wait_approve", "wait_assign", "assigned", "other_open")
_OPEN_SQL = "r.ma_status = 0 AND ISNULL(r.approve_status, 0) <> 2"


def repair_total(p: dict, counts: dict) -> int:
    """Tickets matching the status asked about (the whole period when none)."""
    status = p.get("status")
    if status == "open":
        return sum(counts.get(s, 0) for s in OPEN_STAGES)
    if status in ("done", "cancelled"):
        return counts.get(status, 0)
    return sum(counts.values())


def enabled() -> bool:
    if FACTORY_MODE in {"off", "0", "false", "no"}:
        return False
    if FACTORY_DB_SERVER:
        return True
    try:
        from mi_auth import mi_enabled
    except Exception:
        return False
    return mi_enabled()


def extract_job(text: str) -> str | None:
    """A job number in the text: J + 8 digits, or 8 digits (+ -n) next to the word งาน/job."""
    if not text:
        return None
    m = JOB_J_RE.search(text)
    if m:
        return m.group(0).upper()
    m = _JOB_NUM_RE.search(text)
    return m.group(1) if m else None


# "งานที่เลยกำหนดส่งมีกี่งาน" asked right after a question on J82601825 was answered
# about that one job ("มีงานที่เลยกำหนดส่งอยู่ 1 งาน", prod 2026-11-18). A question about
# many jobs is not a follow-up on the last one — unless it says "งานนี้".
_THIS_JOB_RE = re.compile(r"งานนี้|งานนั้น|จ๊อบนี้|job\s*นี้", re.IGNORECASE)
_MANY_JOBS_RE = re.compile(r"กี่งาน|กี่จ๊อบ|กี่\s*job|งานไหน|มีงาน|งานที่|ทุกงาน|งานทั้งหมด|งานของ|งานลูกค้า|"
                           r"แผนผลิต|แผนการผลิต|มีแผน|ผลิตอะไรบ้าง|ผลิตงานอะไร|ทุกเครื่อง|เครื่องไหน.{0,10}"
                           r"(?:วันนี้|เมื่อวาน|พรุ่งนี้)|(?:วันนี้|เมื่อวาน|พรุ่งนี้|สัปดาห์|อาทิตย์|เดือนนี้).{0,15}"
                           r"เครื่องไหน|เครื่อง\s*[A-Za-z]{1,6}\s*\d|job\s*(?:ที่|ไหน)|มี\s*job|ถูกเปิด|ถูกสร้าง|"
                           r"เปิดใหม่|งานใหม่",
                           re.IGNORECASE)


def looks_like_job_followup(text: str) -> bool:
    if not text or JOB_FOLLOWUP_RE.search(text) is None:
        return False
    return bool(_THIS_JOB_RE.search(text)) or not _MANY_JOBS_RE.search(text)


def mentions_ops(text: str) -> bool:
    return bool(text and OPS_TRIGGER_RE.search(text))


# Whether a list answer gets its table: fixed rules, not the small planner — it
# took "ของเดือนตุลาคมหล่ะ" (a new month) for a mere check and dropped the table
# (prod, 2026-11-18). No table only for a check / doubt about the last answer
# ("…เลยหรอ", "จริงเหรอ", "ใช่ไหม") or a pointed question ("แพงสุด"); a request
# for a table always wins.
_WANTS_TABLE_RE = re.compile(
    r"ตาราง|excel|เอ็กเซล|เอ็กซ์เซล|ขอดู|ขอรายการ|ขอรายชื่อ|แสดงรายการ|รายการทั้งหมด|\blist\b|ลิสต์",
    re.IGNORECASE)
_POLITE = r"(?:ครับ|คับ|ค่ะ|คะ|จ้า|จ้ะ|นะ)?"
_CHECK_RE = re.compile(
    r"(?:หรอ|เหรอ|หรือ)\s*" + _POLITE + r"\s*[?？]*\s*$"
    r"|เลย(?:หรอ|เหรอ|หรือ|ไหม|มั้ย)"
    r"|จริง(?:หรอ|เหรอ|หรือ|ไหม|มั้ย|ดิ|เปล่า)|แน่ใจ"
    r"|ถูกต้อง(?:ไหม|มั้ย|หรือเปล่า|ป่ะ)|ใช่(?:ไหม|มั้ย|หรือเปล่า|ป่ะ)"
    r"|ทำไม(?:เยอะ|น้อย|มาก)|(?:เยอะ|น้อย|มาก)(?:จัง|ขนาดนี้|ขนาดนั้น)"
    r"|(?:แพง|ถูก|มาก|น้อย|สูง|ต่ำ|เยอะ|นาน)(?:ที่)?สุด")


def wants_list(question: str) -> bool:
    q = (question or "").strip()
    return bool(_WANTS_TABLE_RE.search(q)) or not _CHECK_RE.search(q)


# "ถ้าให้แสดงมาทั้ง 661 งานเลยได้มั้ย" got the same 10-row table again (prod,
# 2026-11-18). Asking for everything / Excel gets every row (up to FULL_MAX) in
# the code-built table; the model still sees only MAX_ROWS of them, so the
# answer costs the same. A bare "ทั้งหมดกี่งาน" (a count) is not a list request.
FULL_MAX = 1000
_ALL_RE = re.compile(
    r"excel|เอ็กเซล|เอ็กซ์เซล|export|ดาวน์โหลด|ทั้ง\s*[\d,]+\s*(?:งาน|ใบ|รายการ|อัน)"
    r"|(?:แสดง|ขอ|ดู|เอา|อยากได้|ลิสต์|list|รายการ|รายชื่อ|ตาราง).{0,25}(?:ทั้งหมด|ครบ|ทุกงาน|ทุกใบ|ทุกรายการ)",
    re.IGNORECASE)


def wants_all(question: str) -> bool:
    return bool(_ALL_RE.search((question or "").strip()))


# Tables list every row by default (owner, 2026-12-03: "เอาทุกๆส่วนมาทั้งหมดเลย" — a user who
# wants fewer says how many). "ขอ 10 งานล่าสุด", "แค่ 5 รายการ", "top 20" → that many rows.
_TOP_RE = re.compile(
    r"(?:ขอ|แค่|เอา|ดู|แสดง|top|ล่าสุด|แรก)\s*(?:ดู|แค่|เฉพาะ)?\s*(\d{1,4})\s*(?:งาน|ใบ|รายการ|อันดับ|อัน|แถว|เครื่อง)"
    r"|(\d{1,4})\s*(?:งาน|ใบ|รายการ|อันดับ|อัน|แถว)\s*(?:ล่าสุด|แรก|สุดท้าย)"
    r"|\btop\s*(\d{1,4})",
    re.IGNORECASE)


def wants_top(question: str) -> int | None:
    m = _TOP_RE.search((question or "").strip())
    n = int(m.group(1) or m.group(2) or m.group(3)) if m else 0
    return n if 0 < n < FULL_MAX else None


# ── safe values for OPENQUERY (it takes no parameters) ──────────────────────

def safe_job(job: str | None) -> str | None:
    return job.upper() if job and re.fullmatch(r"[A-Za-z0-9\-]{4,20}", job) else None


def safe_keyword(text: str | None) -> str | None:
    """Letters (Thai/English), digits, spaces and - . / ( ) & + only; no SQL or LIKE specials."""
    if not text:
        return None
    kept = re.sub(r"[^0-9A-Za-z฀-๿ \-./()&+]", "", str(text)).strip()
    kept = re.sub(r"\s+", " ", kept)[:40]
    # a lone character or a 1–2 digit number filters nothing real: "ใบแจ้งซ่อมรหัสอนุมัติ 3" became
    # keyword "3", i.e. every ticket whose machine or note holds a 3 (prod 2026-11-19)
    if len(kept.replace(" ", "")) < 2 or (kept.isdigit() and len(kept) < 3):
        return None
    return kept or None


def _day(d: dt.date | None) -> str | None:
    return d.isoformat() if isinstance(d, dt.date) else None


# ── database access ─────────────────────────────────────────────────────────

class _Session:
    """One connection per question; run(inner) executes `inner` on .19."""

    def __enter__(self):
        import pymssql

        if FACTORY_DB_SERVER:
            self.direct = True
            self.conn = pymssql.connect(
                server=FACTORY_DB_SERVER, port=int(os.getenv("FACTORY_DB_PORT", "1433")),
                user=os.getenv("FACTORY_DB_USER", ""), password=os.getenv("FACTORY_DB_PASSWORD", ""),
                database="mi", login_timeout=10, timeout=_DB_TIMEOUT, charset="UTF-8")
        else:
            from mi_auth import MI_DB_PASSWORD, MI_DB_PORT, MI_DB_SERVER, MI_DB_USER

            self.direct = False
            self.conn = pymssql.connect(server=MI_DB_SERVER, port=MI_DB_PORT, user=MI_DB_USER,
                                        password=MI_DB_PASSWORD, database="master", login_timeout=10,
                                        timeout=_DB_TIMEOUT, charset="UTF-8")
        self.cur = self.conn.cursor(as_dict=True)
        return self

    def run(self, inner: str) -> list[dict]:
        sql = inner if self.direct else f"SELECT * FROM OPENQUERY([{FACTORY_LINK}], '{inner.replace(chr(39), chr(39) * 2)}')"
        self.cur.execute(sql)
        return list(self.cur.fetchall())

    def __exit__(self, *exc):
        try:
            self.conn.close()
        except Exception:
            pass


def session() -> _Session:
    return _Session()


# ── 1–3, 6: one job ─────────────────────────────────────────────────────────

def job_queries(job: str) -> dict[str, str]:
    """The fixed queries for one job (job already validated by safe_job)."""
    j = f"'{job}'"
    return {
        "master": f"""SELECT m.jobid, m.job_name, m.custid, c.custName, m.qty1, m.createDate, m.artworkDate, m.ok1,
                m.printDate, m.due1, m.cancelJob, m.deleteJob, m.parent_jobid, m.rfq_mi2, m.docType,
                CONVERT(varchar(40), m.jobid_rfqReference) AS est_ref
            FROM mi.dbo.mi m WITH (NOLOCK) LEFT JOIN mi.dbo.customer c WITH (NOLOCK) ON c.custID = m.custid
            WHERE m.jobid = {j}""",
        # an 'est' row is the estimate a job is opened from; the job points back at it
        "from_est": f"""SELECT TOP 5 m.jobid, m.createDate FROM mi.dbo.mi m WITH (NOLOCK)
            WHERE m.jobid_rfqReference = {j} AND ISNULL(m.docType, '') <> 'est'
            ORDER BY m.createDate DESC""",
        "closed": f"SELECT TOP 1 created, job_qty FROM mi.dbo.mi_close_job WITH (NOLOCK) WHERE job_id = {j} ORDER BY created DESC",
        "plan": f"""SELECT TOP 80 p.machine_id, mc.machine_name, p.plan_date
            FROM mi.dbo.machine_planning p WITH (NOLOCK)
            LEFT JOIN mi.dbo.machine mc WITH (NOLOCK) ON mc.machine_id = p.machine_id
            WHERE p.jobid = {j} AND p.machine_id IS NOT NULL AND p.machine_id <> ''""",
        "production": f"""SELECT h.machine_id, mc.machine_name, COUNT(DISTINCT h.header_id) AS sheets,
                MIN(i.startTime) AS first_start, MAX(i.endTime) AS last_end, SUM(i.qty) AS qty, SUM(i.waste) AS waste
            FROM mi.dbo.timesheet_header h WITH (NOLOCK)
            JOIN mi.dbo.timesheet_item i WITH (NOLOCK) ON i.header_id = h.header_id
            LEFT JOIN mi.dbo.machine mc WITH (NOLOCK) ON mc.machine_id = h.machine_id
            WHERE h.header_id IN (
                SELECT header_id FROM mi.dbo.timesheet_header WITH (NOLOCK) WHERE header_jobid = {j}
                UNION SELECT header_id FROM mi.dbo.timesheet_header WITH (NOLOCK)
                      WHERE plan_id IN (SELECT id FROM mi.dbo.machine_planning WITH (NOLOCK) WHERE jobid = {j})
                UNION SELECT header_id FROM mi.dbo.timesheet_header WITH (NOLOCK)
                      WHERE handwork_plan_id IN (SELECT id FROM mi.dbo.Si_jobopen_man WITH (NOLOCK) WHERE JobID = {j})
                UNION SELECT header_id FROM mi.dbo.timesheet_header WITH (NOLOCK)
                      WHERE packing_plan_id IN (SELECT id FROM mi.dbo.Si_jobopen_packing WITH (NOLOCK) WHERE jobID = {j}))
            GROUP BY h.machine_id, mc.machine_name ORDER BY MIN(i.startTime)""",
        "requests": f"""SELECT COUNT(*) AS n, SUM(qty) AS qty, MIN(delivery_date) AS first_date,
                MAX(delivery_date) AS last_date
            FROM mi.dbo.mi_delivery WITH (NOLOCK) WHERE JobId = {j}""",
        "upcoming": f"""SELECT TOP 5 delivery_date, qty FROM mi.dbo.mi_delivery WITH (NOLOCK)
            WHERE JobId = {j} AND delivery_date >= CONVERT(date, GETDATE()) ORDER BY delivery_date""",
        "delivered": f"""SELECT COUNT(DISTINCT d.ddid) AS dockets, SUM(d.qty) AS qty, MIN(k.createtime) AS first_date,
                MAX(k.createtime) AS last_date
            FROM mi.dbo.mi_delivery_docket_detail d WITH (NOLOCK)
            LEFT JOIN mi.dbo.mi_delivery_docket k WITH (NOLOCK) ON k.ddid = d.ddid
            WHERE d.jobid = {j} AND ISNULL(k.canceled, 0) = 0""",
        "pallets": f"""SELECT COUNT(*) AS pallets, SUM(qty_pieces) AS pieces, MAX(product_date) AS last_product_date,
                SUM(CASE WHEN receive_status = 1 THEN 1 ELSE 0 END) AS received,
                SUM(CASE WHEN issue_status = 1 THEN 1 ELSE 0 END) AS issued,
                SUM(CASE WHEN issue_status = 1 THEN qty_pieces ELSE 0 END) AS issued_pieces
            FROM mi.dbo.FG_Product_Pallet WITH (NOLOCK) WHERE job_id = {j}""",
        # QC_MASTER is small (183k heads, 144k details, 2026-11-19): no id window. The old
        # "newest 20,000 heads" window missed part of 2026 (23,165 heads dated this year).
        # problem_all = pieces sampled (AQL), problem_fail = pieces with a MAJOR defect
        # (equal to the major count on 137 of 144 inspections); minor defects are not fails.
        "qc": f"""SELECT COUNT(*) AS inspections, SUM(problem_all) AS checked, SUM(problem_fail) AS failed,
                SUM(CASE WHEN problem_fail > 0 THEN 1 ELSE 0 END) AS failed_inspections,
                MIN(qc_datetime) AS first_date, MAX(qc_datetime) AS last_date
            FROM QC_MASTER.dbo.tb_qc_head WITH (NOLOCK) WHERE job_id = {j}""",
        "qc_problems": f"""SELECT TOP 5 p.problem_name, SUM(d.major_count) AS major, SUM(d.minor_count) AS minor
            FROM QC_MASTER.dbo.tb_qc_detail d WITH (NOLOCK)
            JOIN QC_MASTER.dbo.tb_qc_head h WITH (NOLOCK) ON h.qc_head_id = d.qc_head_id
            LEFT JOIN QC_MASTER.dbo.tb_qc_problem p WITH (NOLOCK) ON p.problem_id = d.problem_id
            WHERE h.job_id = {j} AND (d.major_count > 0 OR d.minor_count > 0)
            GROUP BY p.problem_name ORDER BY SUM(d.major_count) + SUM(d.minor_count) DESC""",
        "checklists": f"""SELECT COUNT(*) AS n, SUM(CASE WHEN status_approved = '1' THEN 1 ELSE 0 END) AS approved,
                MAX(doc_date) AS last_date
            FROM mi.dbo.tb_timesheet_checklist_qc_head WITH (NOLOCK) WHERE jobid = {j}""",
    }


def job_overview(job: str) -> dict:
    """Everything about one job. Raises on a DB error; {'found': False} when unknown."""
    job = safe_job(job)
    if not job:
        return {"found": False, "job": None}
    out: dict = {"job": job}
    with session() as s:
        qs = job_queries(job)
        master = s.run(qs["master"])
        if not master:
            return {"found": False, "job": job}
        out["found"] = True
        out["master"] = master[0]
        if is_estimate(master[0]):
            # never planned, produced, shipped or closed (8,748 of them, 2026-12-03): follow the job instead
            jobs = [r["jobid"] for r in s.run(qs["from_est"])]
            out["jobs_opened"] = jobs
        else:
            for key in ("closed", "plan", "production", "requests", "upcoming", "delivered", "pallets", "qc",
                        "qc_problems", "checklists"):
                out[key] = s.run(qs[key])
    if out.get("jobs_opened"):
        job_o = job_overview(out["jobs_opened"][0])
        if job_o.get("found") and not is_estimate(job_o["master"]):
            job_o["from_est"] = {"est": job, "jobs": out["jobs_opened"]}
            return job_o
    return out


def is_estimate(master: dict) -> bool:
    """mi keeps estimates beside jobs: docType 'est', the numeric ids (26120037). A job
    (docType 'job', the J ids) is opened from one and points back at it (6,083 of 6,112
    jobs in 480 days, 2026-12-03). An estimate is never planned, produced, shipped or
    closed, so it is no open job."""
    return str(master.get("docType") or "").strip().lower() == "est"


# ── 4: due soon / overdue ───────────────────────────────────────────────────

def effective_range(p: dict, today: dt.date) -> tuple[dt.date, dt.date]:
    """The date range a question really covers once the defaults are filled in."""
    kind = p.get("kind")
    if kind == "overdue":   # due dates years ago on recent jobs are data-entry noise: the last 30 days only
        yesterday = today - dt.timedelta(days=1)
        d_from, d_to = p.get("date_from"), p.get("date_to")
        if d_from and d_from > yesterday:
            # "วันนี้มีงานไหนเลยกำหนด" means as of today, not due today: gpt-6-luna planned
            # today..today, an empty range once it ends yesterday, and answered 0 (2026-12-16)
            d_from = d_to = None
        return d_from or today - dt.timedelta(days=30), min(d_to or yesterday, yesterday)
    # repairs and QC are records of what happened: a range never runs past today
    # ("สัปดาห์นี้ (16–22 พ.ย.)" was shown on the 19th, prod 2026-11-19)
    if kind == "repairs":
        back = 90 if p.get("status") == "open" else 7
        return p.get("date_from") or today - dt.timedelta(days=back), min(p.get("date_to") or today, today)
    if kind == "qc":
        return p.get("date_from") or today - dt.timedelta(days=7), min(p.get("date_to") or today, today)
    if kind in ("production", "opened"):   # "วันนี้มีงานไหนผลิตบ้าง": one day unless a range is asked
        d_from = p.get("date_from") or p.get("date_to") or today
        return d_from, max(p.get("date_to") or d_from, d_from)
    return p.get("date_from") or today, p.get("date_to") or today + dt.timedelta(days=7)


# What has left the factory: the larger of the delivery dockets (cancelled ones
# out) and the FG pallets issued from the store — many jobs ship on pallets alone
# with no docket, and counted as overdue with "ส่งแล้ว 0" (2026-11-18).
_SHIPPED = ("CASE WHEN ISNULL(x.delivered, 0) > ISNULL(f.issued, 0) "
            "THEN ISNULL(x.delivered, 0) ELSE ISNULL(f.issued, 0) END")


def due_queries(p: dict, today: dt.date) -> tuple[str, str]:
    """(rows, count) for jobs due in a range ('due') or past due and not fully delivered ('overdue')."""
    kw = safe_keyword(p.get("keyword"))
    d_from, d_to = effective_range(p, today)
    # Jobs renamed "ยกเลิก …" are cancelled in practice even when the cancel flag isn't set.
    # docType 'est' = an estimate, not a job: 543 of 667 "overdue" were estimates (2026-12-03)
    where = ["m.createDate >= DATEADD(day, -240, GETDATE())", "ISNULL(m.docType, '') <> 'est'", "ISNULL(m.cancelJob, 0) = 0",
             "ISNULL(m.deleteJob, 0) = 0", "LEN(m.due1) = 10", "m.job_name NOT LIKE N'%ยกเลิก%'",
             "NOT EXISTS (SELECT 1 FROM mi.dbo.mi_close_job c WITH (NOLOCK) WHERE c.job_id = m.jobid)",
             f"m.due1 >= '{_day(d_from)}'", f"m.due1 <= '{_day(d_to)}'"]
    if p.get("kind") == "overdue":
        where.append(f"{_SHIPPED} < m.qty1")
    order = "m.due1, m.jobid"
    if kw:
        where.append(f"(m.job_name LIKE N'%{kw}%' OR c.custName LIKE N'%{kw}%' OR m.jobid = '{kw}')")
    w = " AND ".join(where)
    base = f"""FROM mi.dbo.mi m WITH (NOLOCK)
        LEFT JOIN mi.dbo.customer c WITH (NOLOCK) ON c.custID = m.custid
        OUTER APPLY (SELECT SUM(d.qty) AS delivered FROM mi.dbo.mi_delivery_docket_detail d WITH (NOLOCK)
                     LEFT JOIN mi.dbo.mi_delivery_docket k WITH (NOLOCK) ON k.ddid = d.ddid
                     WHERE d.jobid = m.jobid AND ISNULL(k.canceled, 0) = 0) x
        OUTER APPLY (SELECT SUM(fp.qty_pieces) AS issued FROM mi.dbo.FG_Product_Pallet fp WITH (NOLOCK)
                     WHERE fp.job_id = m.jobid AND fp.issue_status = 1) f
        WHERE {w}"""
    rows = (f"SELECT TOP {FULL_MAX} m.jobid, m.job_name, c.custName, m.qty1, m.due1, m.printDate, "
            f"{_SHIPPED} AS delivered {base} ORDER BY {order}")
    # no_record: neither a docket nor an issued pallet — the system can't tell whether those
    # are still to ship or went out some way it doesn't record (most overdue samples, 2026-11-18)
    by_day = (f"SELECT m.due1, COUNT(*) AS n, SUM(CASE WHEN {_SHIPPED} = 0 THEN 1 ELSE 0 END) AS no_record "
              f"{base} GROUP BY m.due1 ORDER BY m.due1")
    return rows, by_day


def due_jobs(p: dict, today: dt.date | None = None) -> dict:
    today = today or _bangkok_today()
    rows_sql, by_day_sql = due_queries(p, today)
    with session() as s:
        rows = s.run(rows_sql)
        days = s.run(by_day_sql)
    by_day = [(str(r.get("due1")), int(r.get("n") or 0)) for r in days]
    return {"rows": rows, "count": sum(n for _, n in by_day), "by_day": by_day,
            "no_record": sum(int(r.get("no_record") or 0) for r in days)}


# ── 4b: one customer's open jobs ("งานของลูกค้า X ถึงไหนบ้าง") ──────────────
# An AE rarely has the job numbers at hand. Open = not closed, not cancelled
# (flag or "ยกเลิก" in the name), opened in the last 240 days (older open jobs
# are data-entry leftovers, as for due dates). Each job's stage comes from the
# same shipped measure as overdue (dockets or issued FG pallets) and from its
# time sheets — both checked against the MI screens on 2026-11-18. Most open jobs
# are fully shipped and only wait to be closed in MI (244 of สยามยีเอส's 295,
# 2026-12-03): those come last, the ones still to ship first.
CUSTOMER_STAGE = {"shipped": "ส่งครบแล้ว (รอปิดงาน)", "partial": "ส่งแล้วบางส่วน",
                  "producing": "เริ่มผลิตแล้ว ยังไม่ได้ส่ง", "not_started": "ยังไม่มีบันทึกการผลิต"}
CUSTOMER_STAGES = ("not_started", "producing", "partial", "shipped")


def customer_query(p: dict, today: dt.date) -> str | None:
    kw = safe_keyword(p.get("keyword"))
    if not kw:
        return None
    t = _day(today)
    # every open job, not a page: the stage counts are taken from these rows
    return f"""SELECT TOP {FULL_MAX} m.jobid, m.job_name, c.custName, m.qty1, m.due1, m.printDate,
            {_SHIPPED} AS delivered, pr.last_prod,
            CASE WHEN m.qty1 > 0 AND {_SHIPPED} >= m.qty1 THEN 'shipped' WHEN {_SHIPPED} > 0 THEN 'partial'
                 WHEN pr.last_prod IS NOT NULL THEN 'producing' ELSE 'not_started' END AS stage,
            CASE WHEN LEN(m.due1) = 10 AND m.due1 < '{t}' AND {_SHIPPED} < m.qty1 THEN 1 ELSE 0 END AS late
        FROM mi.dbo.mi m WITH (NOLOCK)
        LEFT JOIN mi.dbo.customer c WITH (NOLOCK) ON c.custID = m.custid
        OUTER APPLY (SELECT SUM(d.qty) AS delivered FROM mi.dbo.mi_delivery_docket_detail d WITH (NOLOCK)
                     LEFT JOIN mi.dbo.mi_delivery_docket k WITH (NOLOCK) ON k.ddid = d.ddid
                     WHERE d.jobid = m.jobid AND ISNULL(k.canceled, 0) = 0) x
        OUTER APPLY (SELECT SUM(fp.qty_pieces) AS issued FROM mi.dbo.FG_Product_Pallet fp WITH (NOLOCK)
                     WHERE fp.job_id = m.jobid AND fp.issue_status = 1) f
        OUTER APPLY (SELECT MAX(i.endTime) AS last_prod FROM mi.dbo.timesheet_item i WITH (NOLOCK)
                     WHERE i.header_id IN (
                        SELECT header_id FROM mi.dbo.timesheet_header WITH (NOLOCK) WHERE header_jobid = m.jobid
                        UNION SELECT header_id FROM mi.dbo.timesheet_header WITH (NOLOCK)
                              WHERE plan_id IN (SELECT id FROM mi.dbo.machine_planning WITH (NOLOCK)
                                                WHERE jobid = m.jobid)
                        UNION SELECT header_id FROM mi.dbo.timesheet_header WITH (NOLOCK)
                              WHERE handwork_plan_id IN (SELECT id FROM mi.dbo.Si_jobopen_man WITH (NOLOCK)
                                                         WHERE JobID = m.jobid)
                        UNION SELECT header_id FROM mi.dbo.timesheet_header WITH (NOLOCK)
                              WHERE packing_plan_id IN (SELECT id FROM mi.dbo.Si_jobopen_packing WITH (NOLOCK)
                                                        WHERE jobID = m.jobid))) pr
        WHERE m.createDate >= DATEADD(day, -240, GETDATE()) AND ISNULL(m.docType, '') <> 'est'
          AND ISNULL(m.cancelJob, 0) = 0 AND ISNULL(m.deleteJob, 0) = 0 AND m.job_name NOT LIKE N'%ยกเลิก%'
          AND NOT EXISTS (SELECT 1 FROM mi.dbo.mi_close_job z WITH (NOLOCK) WHERE z.job_id = m.jobid)
          AND (c.custName LIKE N'%{kw}%' OR m.custid = '{kw}' OR m.job_name LIKE N'%{kw}%')
        ORDER BY CASE WHEN m.qty1 > 0 AND {_SHIPPED} >= m.qty1 THEN 1 ELSE 0 END,
                 CASE WHEN LEN(m.due1) = 10 THEN m.due1 ELSE '9999' END, m.jobid"""


def customer_jobs(p: dict, today: dt.date | None = None) -> dict:
    """A customer's open jobs (every one, up to FULL_MAX) with their stage; the
    counts come from the rows, so the stage work runs once."""
    today = today or _bangkok_today()
    sql = customer_query(p, today)
    if not sql:
        return {"rows": [], "count": 0, "stages": {}, "late": 0, "customers": []}
    with session() as s:
        rows = s.run(sql)
    stages: dict[str, int] = {}
    names: dict[str, int] = {}
    for r in rows:
        stages[r.get("stage")] = stages.get(r.get("stage"), 0) + 1
        name = (r.get("custName") or "-").strip()
        names[name] = names.get(name, 0) + 1
    return {"rows": rows, "count": len(rows), "stages": stages, "late": sum(int(r.get("late") or 0) for r in rows),
            "customers": sorted(names.items(), key=lambda kv: -kv[1]), "capped": len(rows) >= FULL_MAX}


# ── 4c: production by day — the MI Production Dashboard ("วันนี้มีงานไหนผลิตบ้าง") ──
# Read from the dashboard's own API (192.168.5.32:8081 …/dashboard/api/dashboard_data.php,
# machine plan + time sheets), so the bot says exactly what the dashboard shows
# (user, 2026-12-03: "เอามาตอบให้ตรง"). A working day runs 08:00 → 08:00 the next day;
# one row per planned machine-job; the summary is the sum of the rows (plan = targets
# of rows not flagged "suspect"). The operator (workers) and AE names are dropped on
# arrival. Fast (0.05–0.35 s a day), any past or future date, shift day/night.
DASHBOARD_URL = os.getenv("FACTORY_DASHBOARD_URL",
                          "http://192.168.5.32:8081/planning/totalqty/dashboard/api/dashboard_data.php")
PROD_MAX_DAYS = 7
# the dashboard's own words (its STATUS / ST_TH tables)
PROD_STATUS_TH = {"Running": "กำลังผลิต", "Setup": "ตั้งเครื่อง", "Stop": "หยุดเครื่อง",
                  "Cleaning": "ล้างเครื่อง / เปลี่ยนงาน", "Finish": "เสร็จสิ้น",
                  "Waiting": "รอ (ตั้งเครื่องแล้ว ยังไม่วิ่งงาน)", "NotMet": "ไม่ได้ตามแผน",
                  "NotStarted": "ยังไม่เริ่ม"}
PROD_STATUS_ORDER = ("Running", "Setup", "Waiting", "Stop", "Cleaning", "NotStarted", "Finish", "NotMet")
PROD_STATUS_GROUPS = {"running": {"Running"}, "stopped": {"Stop", "Cleaning"},
                      "waiting": {"Waiting", "Setup", "NotStarted"}, "finished": {"Finish"}, "not_met": {"NotMet"}}
_PERSON_FIELDS = ("ae", "workers")


def dashboard_day(day: dt.date, shift: str | None = None) -> dict:
    """One working day from the dashboard API, person fields removed."""
    from urllib.parse import urlencode
    from urllib.request import urlopen

    q = {"date": day.isoformat()}
    if shift in ("day", "night"):
        q["shift"] = shift
    with urlopen(f"{DASHBOARD_URL}?{urlencode(q)}", timeout=20) as r:   # fixed host; date/shift validated
        data = json.loads(r.read().decode("utf-8"))
    for dep in data.get("departments") or []:
        for m in dep.get("machines") or []:
            for f in _PERSON_FIELDS:
                m.pop(f, None)
            m["dept"] = dep.get("name")
            m["date"] = day.isoformat()
    return data


def _prod_sum(rows: list[dict]) -> dict:
    plan = sum(float(m.get("target") or 0) for m in rows if not m.get("suspect"))
    made = sum(float(m.get("produced") or 0) for m in rows)
    waste = sum(float(m.get("waste") or 0) for m in rows)
    return {"planTotal": plan, "producedTotal": made, "wasteTotal": waste,
            "progressPct": round(made / plan * 100, 2) if plan else 0,
            "wastePct": round(waste / made * 100, 2) if made else 0}


def _prod_match(m: dict, kw: str) -> bool:
    hay = " ".join(str(m.get(k) or "") for k in ("machine", "machineId", "jobNo", "jobName", "dept", "part"))
    return kw.lower() in hay.lower()


def production(p: dict, today: dt.date | None = None) -> dict:
    today = today or _bangkok_today()
    d_from, d_to = effective_range(dict(p, kind="production"), today)
    days = [d_from + dt.timedelta(days=i) for i in range((d_to - d_from).days + 1)]
    kw = safe_keyword(p.get("keyword"))
    shift = p.get("shift") if p.get("shift") in ("day", "night") else None
    wanted = PROD_STATUS_GROUPS.get(p.get("status") or "")
    out: dict = {"days": [], "rows": [], "status": {}, "depts": {}, "stopped_hours": [], "alerts": [],
                 "top_waste": [], "cut_days": max(0, len(days) - PROD_MAX_DAYS), "shift": shift}
    every: list[dict] = []
    for day in days[:PROD_MAX_DAYS]:
        data = dashboard_day(day, shift)
        rows = []
        for dep in data.get("departments") or []:
            for m in dep.get("machines") or []:
                for f in _PERSON_FIELDS:
                    m.pop(f, None)
                m["dept"], m["date"] = dep.get("name"), day.isoformat()
                rows.append(m)
        if kw:
            rows = [m for m in rows if _prod_match(m, kw)]
        summ = dict(_prod_sum(rows), date=day.isoformat(), lastUpdate=data.get("lastUpdate"), plans=len(rows))
        if not kw:   # the dashboard's own machine counts (they follow its badge rules)
            s0 = data.get("summary") or {}
            summ.update({k: s0.get(k) for k in ("machinesRunning", "machinesStopped", "machinesTotal")})
        out["days"].append(summ)
        every += rows
        for n in data.get("nonProduction") or []:
            if not kw or kw.lower() in str(n.get("machine") or "").lower():
                out["stopped_hours"].append(dict(n, date=day.isoformat()))
        if len(days) == 1:
            out["alerts"] = [a for a in data.get("alerts") or [] if a.get("level") in ("red", "amber")]
            out["top_waste"] = [w for w in data.get("topWaste") or []
                                if not kw or kw.lower() in str(w.get("machine") or "").lower()]
    for m in every:
        out["status"][m.get("status")] = out["status"].get(m.get("status"), 0) + 1
        d = out["depts"].setdefault(m.get("dept") or "-", {"plans": 0, "rows": []})
        d["plans"] += 1
        d["rows"].append(m)
    out["depts"] = {k: dict(_prod_sum(v["rows"]), plans=v["plans"]) for k, v in out["depts"].items()}
    out["total"] = _prod_sum(every)
    out["rows"] = [m for m in every if not wanted or m.get("status") in wanted]
    return out


# ── 4d: jobs opened (created) in a day or range ─────────────────────────────
# By mi.createDate; estimates (docType 'est', the 26xxxxxx numbers) are not jobs.
# Cancelled ones (flag, or "ยกเลิก" in the name) are listed and counted apart.
_CANCELLED = "CASE WHEN ISNULL(m.cancelJob, 0) = 1 OR m.job_name LIKE N'%ยกเลิก%' THEN 1 ELSE 0 END"


def opened_queries(p: dict, today: dt.date) -> tuple[str, str, str, str]:
    kw = safe_keyword(p.get("keyword"))
    d_from, d_to = effective_range(dict(p, kind="opened"), today)
    where = [f"m.createDate >= '{_day(d_from)}'", f"m.createDate < '{_day(d_to + dt.timedelta(days=1))}'",
             "ISNULL(m.docType, '') <> 'est'", "ISNULL(m.deleteJob, 0) = 0"]
    if kw:
        where.append(f"(c.custName LIKE N'%{kw}%' OR m.job_name LIKE N'%{kw}%' OR m.custid = '{kw}')")
    base = (f"FROM mi.dbo.mi m WITH (NOLOCK) LEFT JOIN mi.dbo.customer c WITH (NOLOCK) ON c.custID = m.custid "
            f"WHERE {' AND '.join(where)}")
    rows = (f"SELECT TOP {FULL_MAX} m.jobid, m.job_name, c.custName, m.qty1, m.due1, m.createDate, "
            f"{_CANCELLED} AS cancelled {base} ORDER BY m.createDate, m.jobid")
    summary = f"SELECT COUNT(*) AS n, SUM({_CANCELLED}) AS cancelled {base}"
    by_day = (f"SELECT CONVERT(varchar(10), m.createDate, 120) AS d, COUNT(*) AS n {base} "
              "GROUP BY CONVERT(varchar(10), m.createDate, 120) ORDER BY CONVERT(varchar(10), m.createDate, 120)")
    by_customer = (f"SELECT MAX(c.custName) AS custName, COUNT(*) AS n {base} "   # every customer
                   "GROUP BY m.custid ORDER BY COUNT(*) DESC, MAX(c.custName)")
    return rows, summary, by_day, by_customer


def opened_jobs(p: dict, today: dt.date | None = None) -> dict:
    today = today or _bangkok_today()
    rows_sql, summary_sql, by_day_sql, by_customer_sql = opened_queries(p, today)
    with session() as s:
        rows = s.run(rows_sql)
        summary = (s.run(summary_sql) or [{}])[0]
        by_day = s.run(by_day_sql)
        by_customer = s.run(by_customer_sql)
    return {"rows": rows, "count": int(summary.get("n") or 0), "cancelled": int(summary.get("cancelled") or 0),
            "by_day": [(str(r.get("d")), int(r.get("n") or 0)) for r in by_day],
            "by_customer": [((r.get("custName") or "-").strip(), int(r.get("n") or 0)) for r in by_customer]}


# ── 5: machine repairs ──────────────────────────────────────────────────────

def repair_queries(p: dict, today: dt.date) -> tuple[str, str]:
    kw = safe_keyword(p.get("keyword"))
    status = p.get("status") or "any"
    d_from, d_to = effective_range(dict(p, kind="repairs"), today)
    where = [f"r.notify_datetime >= '{_day(d_from)}'", f"r.notify_datetime < '{_day(d_to + dt.timedelta(days=1))}'"]
    if kw:
        where.append(f"(m.machine_name LIKE N'%{kw}%' OR r.machine_id = '{kw}' "
                     f"OR CAST(r.ma_remark AS nvarchar(max)) LIKE N'%{kw}%')")
    joins = """FROM MAINTENANCE_MACHINE.dbo.ma_request r WITH (NOLOCK)
        LEFT JOIN MAINTENANCE_MACHINE.dbo.v_machine m WITH (NOLOCK)
          ON m.machine_id COLLATE DATABASE_DEFAULT = r.machine_id COLLATE DATABASE_DEFAULT"""
    # the counts cover the whole period (so "ค้างซ่อม 140" sits next to how many were done)
    counts = (f"SELECT {REPAIR_STAGE_SQL} AS stage, COUNT(*) AS n {joins} WHERE {' AND '.join(where)} "
              f"GROUP BY {REPAIR_STAGE_SQL}")
    if status in {"open", "done", "cancelled"}:
        where.append({"open": _OPEN_SQL, "done": "r.ma_status = 1", "cancelled": "r.ma_status = 2"}[status])
    rows = (f"SELECT TOP {FULL_MAX} r.ma_id, r.notify_datetime, r.need_datetime, r.machine_id, m.machine_name, "
            f"{REPAIR_STAGE_SQL} AS stage, r.ma_complete_date, "
            f"LEFT(CAST(r.ma_remark AS nvarchar(max)), 200) AS problem, "
            f"LEFT(CAST(r.ma_solution_ma AS nvarchar(max)), 200) AS solution {joins} WHERE {' AND '.join(where)} "
            f"ORDER BY r.notify_datetime DESC")
    return rows, counts


def repairs(p: dict, today: dt.date | None = None) -> dict:
    today = today or _bangkok_today()
    rows_sql, counts_sql = repair_queries(p, today)
    with session() as s:
        rows = s.run(rows_sql)
        counts = {str(r["stage"]): int(r["n"] or 0) for r in s.run(counts_sql)}
    return {"rows": rows, "counts": counts}


# ── 6: QC overview ──────────────────────────────────────────────────────────

def qc_queries(p: dict, today: dt.date) -> tuple[str, str, str, str]:
    kw = safe_keyword(p.get("keyword"))
    d_from, d_to = effective_range(dict(p, kind="qc"), today)
    where = [f"h.qc_datetime >= '{_day(d_from)}'", f"h.qc_datetime < '{_day(d_to + dt.timedelta(days=1))}'"]
    if kw:
        where.append(f"(h.job_id = '{kw}' OR h.machine_id = '{kw}' OR h.job_description LIKE N'%{kw}%')")
    w = " AND ".join(where)
    summary = (f"SELECT COUNT(*) AS inspections, COUNT(DISTINCT h.job_id) AS jobs, SUM(h.problem_all) AS checked, "
               f"SUM(h.problem_fail) AS failed, SUM(CASE WHEN h.problem_fail > 0 THEN 1 ELSE 0 END) AS failed_inspections "
               f"FROM QC_MASTER.dbo.tb_qc_head h WITH (NOLOCK) WHERE {w}")
    defects = (f"SELECT SUM(d.major_count) AS major, SUM(d.minor_count) AS minor "
               f"FROM QC_MASTER.dbo.tb_qc_detail d WITH (NOLOCK) "
               f"JOIN QC_MASTER.dbo.tb_qc_head h WITH (NOLOCK) ON h.qc_head_id = d.qc_head_id WHERE {w}")
    problems = f"""SELECT TOP 10 p.problem_name, COUNT(*) AS times, SUM(d.major_count) AS major, SUM(d.minor_count) AS minor
        FROM QC_MASTER.dbo.tb_qc_detail d WITH (NOLOCK)
        JOIN QC_MASTER.dbo.tb_qc_head h WITH (NOLOCK) ON h.qc_head_id = d.qc_head_id
        LEFT JOIN QC_MASTER.dbo.tb_qc_problem p WITH (NOLOCK) ON p.problem_id = d.problem_id
        WHERE {w} AND (d.major_count > 0 OR d.minor_count > 0)
        GROUP BY p.problem_name ORDER BY COUNT(*) DESC"""
    jobs = f"""SELECT TOP 10 h.job_id, MAX(h.job_description) AS job_name, COUNT(*) AS inspections,
            SUM(h.problem_fail) AS failed
        FROM QC_MASTER.dbo.tb_qc_head h WITH (NOLOCK) WHERE {w} AND h.problem_fail > 0
        GROUP BY h.job_id ORDER BY SUM(h.problem_fail) DESC"""
    return summary, problems, jobs, defects


def qc_overview(p: dict, today: dt.date | None = None) -> dict:
    today = today or _bangkok_today()
    summary_sql, problems_sql, jobs_sql, defects_sql = qc_queries(p, today)
    with session() as s:
        summary = (s.run(summary_sql) or [{}])[0]
        problems = s.run(problems_sql)
        jobs = s.run(jobs_sql)
        defects = (s.run(defects_sql) or [{}])[0]
    return {"summary": summary, "problems": problems, "jobs": jobs, "defects": defects}


# ── planner for the non-job questions (small AI call, cached) ───────────────

def _bangkok_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=7))).replace(tzinfo=None)


def _bangkok_today() -> dt.date:
    return _bangkok_now().date()


_PLAN_PROMPT = (
    "คุณเป็นตัวแยกคำสั่งของ chatbot ภายในโรงพิมพ์ ระบบดูข้อมูลโรงงานได้ 7 แบบ ตอบ JSON เท่านั้น:\n"
    '{"kind": "due"|"overdue"|"repairs"|"qc"|"customer"|"production"|"opened"|"none", "date_from": "YYYY-MM-DD"|null, '
    '"date_to": "YYYY-MM-DD"|null, "keyword": string|null, "status": "open"|"done"|"cancelled"|"running"|"stopped"|"waiting"|"finished"|"not_met"|"any", "shift": "day"|"night"|null}\n'
    "- due: งานที่ถึงกำหนดส่ง/ต้องส่งในช่วงเวลาหนึ่ง (เช่น 'สัปดาห์นี้มีงานต้องส่งกี่งาน')\n"
    "- overdue: งานที่เลยกำหนดส่งแล้วแต่ยังส่งไม่ครบ ('วันนี้/ตอนนี้มีงานไหนเลยกำหนด' = ณ วันนี้ → วันที่ null ทั้งคู่)\n"
    "- repairs: ใบแจ้งซ่อมเครื่องจักร (status: open=ยังไม่เสร็จ/ค้างซ่อม, done=ซ่อมเสร็จ, cancelled=ยกเลิก, any)\n"
    "- qc: ผลตรวจ QC / ปัญหาคุณภาพในช่วงเวลาหนึ่ง\n"
    "- customer: งานที่ยังไม่ปิดของลูกค้าหรือแบรนด์หนึ่ง และแต่ละงานถึงไหนแล้ว (เช่น 'งานของลูกค้า X ถึงไหนบ้าง', "
    "'ลูกค้า X มีงานค้างอะไรบ้าง', 'งาน Weber ตอนนี้เป็นยังไง') — keyword = ชื่อลูกค้าหรือแบรนด์ (ต้องมี) · "
    "ถ้าถามเรื่องใบประเมินราคา/ราคา/เคาะราคาของลูกค้า ให้ตอบ none · ถ้าถามงานต้องส่งหรือเลยกำหนดของลูกค้า "
    "ให้ใช้ due/overdue พร้อม keyword\n"
    "- production: การผลิตตามแผนประจำวัน (ข้อมูลหน้า Production Dashboard) — งานไหนผลิตอยู่/เสร็จ/ยังไม่เริ่ม "
    "ยอดผลิตเทียบแผน ของเสีย เครื่องหยุด รายวัน/รายเครื่อง/รายแผนก (เช่น 'วันนี้มีงานไหนผลิตบ้าง', "
    "'เมื่อวานเครื่อง L444 ผลิตได้เท่าไร', 'พรุ่งนี้มีแผนผลิตอะไรบ้าง', 'ตอนนี้เครื่องไหนหยุดอยู่', "
    "'วันนี้แผนกไดคัทของเสียเท่าไร', 'เดือนที่แล้วงานเสร็จกี่งาน' → finished) — keyword = ชื่อเครื่อง แผนก เลขงาน หรือชื่องาน ถ้ามี · "
    "status: running=กำลังผลิต, stopped=เครื่องหยุด/ล้างเครื่อง, waiting=ยังไม่เริ่ม/รอ/ตั้งเครื่อง, "
    "finished=เสร็จแล้ว, not_met=ไม่ได้ตามแผน, any · shift: day=กะกลางวัน/กะเช้า, night=กะกลางคืน/กะดึก, "
    "null=ทุกกะ · วันทำงานเริ่ม 08:00 ('เมื่อคืน' = กะกลางคืนของเมื่อวาน) · ไม่ระบุวัน → null (วันนี้) · "
    "ผลตรวจ QC ให้ใช้ qc · ใบแจ้งซ่อมให้ใช้ repairs · สถานะของเลขงานเดียวไม่ใช่ production\n"
    "- opened: งานที่เปิด/สร้างใหม่ในระบบในวันหรือช่วงที่ถาม (เช่น 'JOB ที่ถูกเปิดวันที่ 2 ธ.ค. มีกี่ job', "
    "'วันนี้มีงานเปิดใหม่อะไรบ้าง', 'สัปดาห์นี้เปิดงานของลูกค้า X กี่งาน') — keyword = ลูกค้าหรือชื่องาน ถ้ามี · "
    "ไม่ระบุวัน → null ทั้งคู่ (ระบบใช้วันนี้) · ระบุวันเดียว → date_from = date_to = วันนั้น · "
    "สะกดเดือนผิดเล็กน้อย (เช่น 'ธีวาน') ให้เดาเดือนที่ใกล้ที่สุด · ถามราคา/ใบประเมิน/เคาะราคา ให้ตอบ none\n"
    "- none: อย่างอื่น เช่น ถามวิธีซ่อม ความรู้ทั่วไป ขอให้เขียน/คำนวณ หรือไม่ได้ถามข้อมูลที่บันทึกในระบบ\n"
    "วันที่ (รวมวันสุดท้าย) ใช้ตามนี้: {anchors}. พ.ศ. ให้ลบ 543. ไม่ระบุช่วง → null ทั้งคู่\n"
    "keyword: ชื่อเครื่อง ชื่อลูกค้า ชื่องาน หรือเลขงาน ที่ผู้ใช้ต้องการกรอง ไม่มี → null\n"
    "ถ้ามี 'คำถามก่อนหน้า' (อาจหลายข้อเรียงตามเวลา คั่นด้วย →) และคำถามนี้ถามต่อ (เช่น 'แล้วเดือนที่แล้วล่ะ') "
    "ให้ใช้ kind/เงื่อนไขล่าสุดในสายคำถามนั้น เว้นแต่คำถามนี้เปลี่ยน"
)


def _date_anchors(today: dt.date) -> str:
    monday = today - dt.timedelta(days=today.weekday())
    first = today.replace(day=1)
    last_month_end = first - dt.timedelta(days=1)
    next_month_first = (first + dt.timedelta(days=32)).replace(day=1)
    days = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]
    return (
        f"วันนี้ = {today} (วัน{days[today.weekday()]}); พรุ่งนี้ = {today + dt.timedelta(days=1)}; "
        f"เมื่อวาน = {today - dt.timedelta(days=1)}; สัปดาห์นี้ = {monday} ถึง {monday + dt.timedelta(days=6)}; "
        f"สัปดาห์หน้า = {monday + dt.timedelta(days=7)} ถึง {monday + dt.timedelta(days=13)}; "
        f"สัปดาห์ที่แล้ว = {monday - dt.timedelta(days=7)} ถึง {monday - dt.timedelta(days=1)}; "
        f"เดือนนี้ = {first} ถึง {next_month_first - dt.timedelta(days=1)}; "
        f"เดือนที่แล้ว = {last_month_end.replace(day=1)} ถึง {last_month_end}"
    )


def _clean_plan(data: dict) -> dict | None:
    if not isinstance(data, dict):
        return None
    kind = str(data.get("kind") or "none").lower()
    if kind not in {"due", "overdue", "repairs", "qc", "customer", "production", "opened"}:
        return None
    if kind == "customer" and not safe_keyword(data.get("keyword")):
        return None             # every open job of every customer is not an answer

    def day(v):
        try:
            return dt.date.fromisoformat(str(v)[:10]) if v else None
        except ValueError:
            return None

    d_from, d_to = day(data.get("date_from")), day(data.get("date_to"))
    if d_from and d_to and d_from > d_to:
        d_from, d_to = d_to, d_from
    status = str(data.get("status") or "any").lower()
    allowed = set(PROD_STATUS_GROUPS) if kind == "production" else {"open", "done", "cancelled"}
    shift = str(data.get("shift") or "").lower()
    return {"kind": kind, "date_from": d_from, "date_to": d_to, "keyword": safe_keyword(data.get("keyword")),
            "status": status if status in allowed else "any",
            "shift": shift if kind == "production" and shift in ("day", "night") else None,
            "show_list": True}  # plan() sets it from the question (wants_list)


@lru_cache(maxsize=256)
def _plan_cached(question: str, previous: str, today_iso: str) -> tuple[str, str]:
    from llm import LLM_MODEL_CLASSIFIER, _classifier_kwargs, _extract_usage, _get_client

    user = (f"คำถามก่อนหน้า: {previous}\n" if previous else "") + f"คำถาม: {question}"
    res = _get_client().chat.completions.create(
        model=LLM_MODEL_CLASSIFIER,
        messages=[{"role": "system", "content": _PLAN_PROMPT.replace(
            "{anchors}", _date_anchors(dt.date.fromisoformat(today_iso)))},
                  {"role": "user", "content": user}],
        response_format={"type": "json_object"},
        **_classifier_kwargs(LLM_MODEL_CLASSIFIER, 150),
    )
    return res.choices[0].message.content or "{}", json.dumps(_extract_usage(res, LLM_MODEL_CLASSIFIER))


def plan(question: str, previous: str = "") -> tuple[dict | None, dict]:
    try:
        raw, usage = _plan_cached(question.strip(), (previous or "").strip(), _bangkok_today().isoformat())
        p, usage = _clean_plan(json.loads(raw)), json.loads(usage)
    except Exception:
        return None, {}
    if p is not None and p["kind"] in ("customer", "opened"):
        # "งานของลูกค้า X เคาะราคากี่งาน", "งานใหม่ที่เคาะราคาแล้ว" belong to the estimate lookup,
        # whatever the planner says
        import priced_jobs
        if priced_jobs.mentions(question):
            return None, usage
    if p is not None:
        p["full_list"] = wants_all(question)
        p["show_list"] = p["full_list"] or wants_list(question)
        p["limit"] = None if p["full_list"] else wants_top(question)
    return p, usage


def run_plan(p: dict) -> dict:
    if p["kind"] in {"due", "overdue"}:
        return due_jobs(p)
    if p["kind"] == "customer":
        return customer_jobs(p)
    if p["kind"] == "production":
        return production(p)
    if p["kind"] == "opened":
        return opened_jobs(p)
    if p["kind"] == "repairs":
        return repairs(p)
    return qc_overview(p)


# ── data → text for the answer model ───────────────────────────────────────

def _n(v, digits=0) -> str:
    try:
        return f"{float(v):,.{digits}f}"
    except (TypeError, ValueError):
        return "-"


def _when(v, with_time=True) -> str:
    if v is None or v == "":
        return "-"
    if isinstance(v, dt.datetime):
        return v.strftime("%Y-%m-%d %H:%M" if with_time and (v.hour or v.minute) else "%Y-%m-%d")
    return str(v)[:16]


# Where an answer's data came from, written under it by code (user, 2026-12-04: "อยากให้
# มัน output ที่มาของข้อมูลในระบบด้วย") — the screen to check it against, the rules of
# the count, when it was read; the tables too for admins (to check in DBeaver).
JOB_SUMMARY_URL = os.getenv("MI_JOB_SUMMARY_URL",
                            "http://192.168.5.32:8081/planning/totalqty/summary_jobstatus.php?jobid={job}")
WI_PAGE_URL = os.getenv("MI_WI_PAGE_URL", "http://192.168.5.40/planning/mi/mi_wi.php?jobid={job}")
DASHBOARD_PAGE = os.getenv("FACTORY_DASHBOARD_PAGE", "http://192.168.5.32:8081/planning/totalqty/dashboard/index.php")


def _span_text(a, b) -> str:
    return _day(a) if a == b else f"{_day(a)} ถึง {_day(b)}"


def source_note(kind: str, target, data: dict, admin: bool = False, today: dt.date | None = None) -> str:
    """kind 'job' (target = the number asked) or 'ops' (target = the plan)."""
    data = data or {}
    lines = [f"**ที่มาของข้อมูล** · ดึงเมื่อ {_bangkok_now():%d/%m/%Y %H:%M}"]
    tables = ""
    if kind == "job":
        m = data.get("master") or {}
        job = str(m.get("jobid") or target or "")
        if not data.get("found"):
            lines.append(f"- ระบบงาน MI — ไม่พบเลข {target}")
        elif is_estimate(m):
            lines.append(f"- ระบบงาน MI — เลข {job} เป็นเลขประเมินราคา ยังไม่ได้เปิดเป็นงาน")
        else:
            est = data.get("from_est") or {}
            lines += [f"- ระบบงาน MI — งาน {job}" + (f" (เปิดจากเลขประเมินราคา {est['est']})" if est else "")
                      + ": ข้อมูลงาน แผนเครื่อง ใบลงเวลาผลิต ใบส่งของ พาเลทสินค้าสำเร็จรูป และผล QC",
                      "- ยอดส่งแล้ว = ค่าที่มากกว่าระหว่างใบส่งของ (ไม่นับใบที่ยกเลิก) กับพาเลทที่เบิกออกจากคลัง",
                      f"- เปิดเทียบได้ที่: [JOB SUMMARY {job}]({JOB_SUMMARY_URL.format(job=job)}) · "
                      f"[ใบสั่งงาน WI {job}]({WI_PAGE_URL.format(job=job)})"]
        tables = ("mi.dbo.mi, mi_close_job, machine_planning, timesheet_header / timesheet_item, mi_delivery, "
                  "mi_delivery_docket(_detail), FG_Product_Pallet, QC_MASTER.dbo.tb_qc_head / tb_qc_detail")
    else:
        p = target or {}
        k = p.get("kind")
        d_from, d_to = effective_range(p, today or _bangkok_today())
        rng = _span_text(d_from, d_to)
        kw = f" · คำค้น \"{p['keyword']}\"" if p.get("keyword") else ""
        if k in ("due", "overdue"):
            lines += [f"- ระบบงาน MI — {'งานที่เลยกำหนดส่งแล้วแต่ยังส่งไม่ครบ' if k == 'overdue' else 'งานที่ถึงกำหนดส่งลูกค้า'} "
                      f"ตามวันกำหนดส่ง {rng}{kw}",
                      "- นับเฉพาะงานที่ยังไม่ปิดงาน · ไม่รวมงานยกเลิก เลขประเมินราคา (26xxxxxx) และงานที่เปิดเกิน 240 วัน "
                      "· ยอดส่งแล้ว = ค่าที่มากกว่าระหว่างใบส่งของกับพาเลทที่เบิกออกจากคลัง"]
            tables = "mi.dbo.mi (due1), mi_close_job, mi_delivery_docket(_detail), FG_Product_Pallet"
        elif k == "customer":
            lines += [f"- ระบบงาน MI — งานที่ยังไม่ปิดของลูกค้า/แบรนด์ \"{p.get('keyword')}\" ที่เปิดใน 240 วันล่าสุด",
                      "- ขั้นของแต่ละงานดูจากใบลงเวลาผลิต ใบส่งของ และพาเลทที่เบิกออกจากคลัง · ไม่รวมงานยกเลิกและเลขประเมินราคา"]
            tables = ("mi.dbo.mi, customer, mi_close_job, timesheet_header / timesheet_item, machine_planning, "
                      "mi_delivery_docket(_detail), FG_Product_Pallet")
        elif k == "opened":
            lines += [f"- ระบบงาน MI — งานตามวันที่สร้างงาน {rng}{kw}",
                      "- ไม่รวมเลขประเมินราคา (26xxxxxx) และงานที่ถูกลบ · งานที่ยกเลิกแล้วนับรวมและแยกบอก"]
            tables = "mi.dbo.mi (createDate, docType <> 'est', deleteJob = 0), customer"
        elif k == "repairs":
            lines.append(f"- ระบบแจ้งซ่อมเครื่องจักร — ใบแจ้งซ่อมตามวันที่แจ้ง {rng}{kw}")
            tables = "MAINTENANCE_MACHINE.dbo.ma_request, v_machine"
        elif k == "qc":
            lines.append(f"- ระบบ QC — ผลตรวจตามวันที่ตรวจ {rng}{kw}")
            tables = "QC_MASTER.dbo.tb_qc_head, tb_qc_detail, tb_qc_problem"
        elif k == "production":
            days = data.get("days") or []
            span = (days[0]["date"] if len(days) == 1 else f"{days[0]['date']} ถึง {days[-1]['date']}") if days else rng
            shift = {"day": "กะกลางวัน", "night": "กะกลางคืน"}.get(data.get("shift") or "", "ทุกกะ")
            lines += [f"- Production Dashboard — วันที่ {span} · {shift} · วันทำงานนับ 08:00 ถึง 08:00 ของวันถัดไป{kw}",
                      f"- เปิดเทียบได้ที่: [Production Dashboard]({DASHBOARD_PAGE}) (เลือกวันที่และกะให้ตรงกัน)"]
            tables = f"API {DASHBOARD_URL}"
    if admin and tables:
        lines.append(f"- ตาราง/แหล่งข้อมูล (เห็นเฉพาะ admin): {tables}")
    return "\n".join(lines)


def _head() -> str:
    return f"ข้อมูลจากระบบงาน MI ของโรงงาน (ดึงเมื่อ {_bangkok_now():%Y-%m-%d %H:%M})"


def job_context(o: dict) -> str:
    if not o.get("found"):
        return f"{_head()}\nไม่พบเลขงาน {o.get('job') or ''} ในระบบงาน MI"
    m = o["master"]
    if is_estimate(m):
        return "\n".join([
            _head(),
            f"เลข {m.get('jobid')} เป็นเลขประเมินราคา (เอกสาร est ในระบบ MI) ไม่ใช่เลขงานผลิต และยังไม่ได้เปิดเป็นงานผลิต "
            "— จึงไม่มีแผนเครื่อง การผลิต หรือการส่งของ (ต้องบอกผู้ใช้เรื่องนี้ ห้ามตอบว่างานล่าช้าหรือยังไม่ได้ผลิต)",
            f"ชื่อ: {m.get('job_name') or '-'}", f"ลูกค้า: {m.get('custName') or '-'} ({m.get('custid') or '-'})",
            f"จำนวน: {_n(m.get('qty1') or 0)}", f"วันที่สร้าง: {_when(m.get('createDate'))}",
            f"วันกำหนดส่งที่ระบุไว้: {m.get('due1') or '-'}"])
    qty = m.get("qty1") or 0
    out = [_head()]
    est = o.get("from_est")
    if est:
        others = [j for j in est["jobs"] if j != m.get("jobid")]
        out.append(f"ผู้ใช้ถามเลข {est['est']} ซึ่งเป็นเลขประเมินราคา (เอกสาร est) ไม่ใช่เลขงานผลิต — เลขนี้เปิดเป็นงานผลิต "
                   f"{m.get('jobid')} แล้ว ข้อมูลด้านล่างเป็นของงาน {m.get('jobid')} (ต้องบอกผู้ใช้เรื่องนี้)"
                   + (f" · เปิดเป็นงานอื่นด้วย: {', '.join(others)}" if others else ""))
    out += [f"เลขงาน: {m.get('jobid')}", f"ชื่องาน: {m.get('job_name') or '-'}",
           f"ลูกค้า: {m.get('custName') or '-'} ({m.get('custid') or '-'})", f"จำนวนสั่งผลิต: {_n(qty)}",
           f"วันเปิดงาน: {_when(m.get('createDate'))}", f"วันได้อาร์ตเวิร์ก: {m.get('artworkDate') or '-'}",
           f"วัน OK งาน: {m.get('ok1') or '-'}", f"วันกำหนดพิมพ์: {m.get('printDate') or '-'}",
           f"วันกำหนดส่งลูกค้า: {m.get('due1') or '-'}"]
    if m.get("rfq_mi2"):
        out.append(f"เปิดจากใบประเมินราคา: {m['rfq_mi2']}")
    elif m.get("est_ref") and not est:
        out.append(f"เปิดจากเลขประเมินราคา: {m['est_ref']}")
    if "ยกเลิก" in str(m.get("job_name") or "") and not m.get("cancelJob"):
        out.append("หมายเหตุจากชื่องาน: ชื่องานมีคำว่า 'ยกเลิก' — น่าจะเป็นงานที่ยกเลิกแล้ว แม้ระบบยังไม่ได้ติ๊กยกเลิก")
    if m.get("cancelJob"):
        out.append("สถานะ: ยกเลิกงานแล้ว")
    closed = o.get("closed") or []
    out.append(f"ปิดงานแล้ว: {'ใช่ เมื่อ ' + _when(closed[0].get('created')) if closed else 'ยังไม่ปิดงาน'}")

    plan = o.get("plan") or []
    if plan:
        by: dict[str, list] = {}
        for r in plan:
            by.setdefault(r.get("machine_name") or r.get("machine_id") or "-", []).append(str(r.get("plan_date") or ""))
        out.append("แผนเครื่องจักร (วันที่วางแผน):")
        for name, days in by.items():
            days = sorted(d for d in days if d)
            span = f"{days[0]} ถึง {days[-1]}" if len(set(days)) > 1 else (days[0] if days else "-")
            out.append(f"- {name}: {span} ({len(days)} รอบ)")
    else:
        out.append("แผนเครื่องจักร: ยังไม่มี")

    prod = o.get("production") or []
    if prod:
        out.append("บันทึกการผลิตจริง (timesheet) แยกตามเครื่อง:")
        for r in prod:
            out.append(f"- {r.get('machine_name') or r.get('machine_id')}: {_when(r.get('first_start'))} ถึง "
                       f"{_when(r.get('last_end'))} · {r.get('sheets')} ใบบันทึก · ได้ {_n(r.get('qty'))} · "
                       f"เสีย {_n(r.get('waste'))}")
    else:
        out.append("บันทึกการผลิตจริง: ยังไม่มี")

    req = (o.get("requests") or [{}])[0]
    dlv = (o.get("delivered") or [{}])[0]
    out.append(f"ใบขอส่งของ: {req.get('n') or 0} ใบ รวม {_n(req.get('qty'))} "
               f"(นัดส่ง {_when(req.get('first_date'), False)} ถึง {_when(req.get('last_date'), False)})")
    upcoming = o.get("upcoming") or []
    if upcoming:
        out.append("นัดส่งที่ยังไม่ถึง: " + ", ".join(f"{_when(u.get('delivery_date'), False)} จำนวน {_n(u.get('qty'))}"
                                                   for u in upcoming))
    # Two records of goods leaving: delivery dockets, and finished-goods pallets
    # issued from the FG store. Many jobs ship on the pallets alone — the three
    # closed jobs checked on 2026-11-18 had no docket but pallets issued for exactly
    # the ordered qty — so the bot said "ส่งแล้ว 0" for jobs already shipped.
    pal = (o.get("pallets") or [{}])[0]
    docket_qty = float(dlv.get("qty") or 0)
    issued_qty = float(pal.get("issued_pieces") or 0)
    shipped = max(docket_qty, issued_qty)
    left = f" · คงเหลือตามจำนวนสั่ง {_n(max(qty - shipped, 0))}" if qty else ""
    out.append(f"ส่งของแล้ว (ใช้ยอดที่มากกว่าระหว่างใบส่งของกับพาเลทที่เบิกออกจากคลัง): {_n(shipped)}{left}")
    out.append(f"- ตามใบส่งของ: {dlv.get('dockets') or 0} ใบ รวม {_n(docket_qty)}"
               + (f" (ครั้งแรก {_when(dlv.get('first_date'))}, ล่าสุด {_when(dlv.get('last_date'))})"
                  if dlv.get("dockets") else ""))
    out.append(f"- พาเลทสินค้าสำเร็จรูปที่เบิกออกจากคลัง: {pal.get('issued') or 0} พาเลท รวม {_n(issued_qty)} ชิ้น")
    if not dlv.get("dockets") and issued_qty > 0:
        out.append("(งานนี้ไม่มีใบส่งของในระบบ แต่เบิกพาเลทออกจากคลังแล้ว — ส่งของด้วยการเบิกพาเลท "
                   "ห้ามตอบว่ายังไม่ได้ส่งของ)")
    if pal.get("pallets"):
        out.append(f"สินค้าสำเร็จรูป (พาเลท): {pal['pallets']} พาเลท รวม {_n(pal.get('pieces'))} ชิ้น · "
                   f"เข้าคลังแล้ว {pal.get('received') or 0} · เบิกออกแล้ว {pal.get('issued') or 0} · "
                   f"ผลิตล่าสุด {_when(pal.get('last_product_date'), False)}")
    qc = (o.get("qc") or [{}])[0]
    if qc.get("inspections"):
        out.append(f"QC: ตรวจ {qc['inspections']} ครั้ง ({_when(qc.get('first_date'), False)} ถึง "
                   f"{_when(qc.get('last_date'), False)}) · สุ่มตรวจ {_n(qc.get('checked'))} ชิ้น · "
                   f"ไม่ผ่าน (ข้อบกพร่องร้ายแรง major) {_n(qc.get('failed'))} ชิ้น"
                   + (f" ใน {qc['failed_inspections']} ครั้ง" if qc.get("failed_inspections") else ""))
        probs = o.get("qc_problems") or []
        if probs:
            out.append("ปัญหา QC ที่พบ: " + ", ".join(
                f"{p.get('problem_name') or 'อื่นๆ'} (major {p.get('major') or 0}, minor {p.get('minor') or 0})"
                for p in probs))
    else:
        out.append("QC: ยังไม่มีผลตรวจ")
    chk = (o.get("checklists") or [{}])[0]
    if chk.get("n"):
        out.append(f"checklist QC หน้าเครื่อง: {chk['n']} ใบ (อนุมัติแล้ว {chk.get('approved') or 0}) ล่าสุด "
                   f"{_when(chk.get('last_date'), False)}")
    return "\n".join(out)


_NAME_IN_PARENS = re.compile(r"\(\s*(?:คุณ|ช่าง|นาย|นาง|น\.ส\.)?\s*[฀-๿.\s]{2,30}\)")
_KHUN_NAME = re.compile(r"(คุณ|นาย|นางสาว|นาง|น\.ส\.)\s?[฀-๿]{2,20}")


def scrub_names(text: str | None) -> str:
    """Repair notes are typed freely and sometimes end with who did it, e.g.
    '…สั่งซื้อ Sensor 2 ตัว(ณรงค์ศักดิ์)'. Drop such Thai names in brackets and
    'คุณ/นาย/นาง…' names before the text reaches the answer."""
    t = _NAME_IN_PARENS.sub("", text or "")
    t = _KHUN_NAME.sub("", t)
    return re.sub(r"\s{2,}", " ", t).strip(" -,") or "-"


def _cell(v, width: int = 60) -> str:
    return re.sub(r"\s+", " ", str(v if v not in (None, "") else "-")).replace("|", "/").strip()[:width]


def ops_table(p: dict, data: dict) -> str:
    """The list part of a due-date / repair answer as a Markdown table, built in
    code — a model-written table lost its |---| line on prod (2026-11-18).
    Every row fetched (up to FULL_MAX), in the order the query gave them —
    fewer only when the user asked for a number ("ขอ 10 งาน")."""
    kind = p.get("kind")
    rows = (data or {}).get("rows") or []
    if kind == "production" and p.get("show_list") is not False:
        return _production_table(p, data or {})
    if kind not in {"due", "overdue", "repairs", "customer", "opened"} or not rows or p.get("show_list") is False:
        return ""
    shown = rows[:p["limit"]] if p.get("limit") else rows
    prefix = ""
    if kind == "opened":
        bc = (data or {}).get("by_customer") or []
        if len(bc) > 1:   # every customer, not the top few (2026-12-04)
            prefix = (f"**แยกตามลูกค้า ({len(bc):,} ราย)**\n\n| ลูกค้า | จำนวนงาน |\n|---|---:|\n"
                      + "\n".join(f"| {_cell(c)} | {n:,} |" for c, n in bc) + "\n\n")
        total = (data or {}).get("count") or len(rows)
        head = ("| เลขงาน | ชื่องาน | ลูกค้า | จำนวนสั่ง | กำหนดส่ง | เปิดเมื่อ | หมายเหตุ |\n"
                "|---|---|---|---:|---|---|---|")
        body = [f"| {_cell(r.get('jobid'), 14)} | {_cell(r.get('job_name'))} | {_cell(r.get('custName'), 40)} | "
                f"{_n(r.get('qty1'))} | {_cell(r.get('due1'), 10)} | {_when(r.get('createDate'))} | "
                f"{'ยกเลิกแล้ว' if r.get('cancelled') else ''} |" for r in shown]
    elif kind == "customer":
        total = (data or {}).get("count") or len(rows)
        head = ("| เลขงาน | ชื่องาน | ลูกค้า | สั่ง | ส่งแล้ว | ผลิตล่าสุด | กำหนดส่ง | สถานะ |\n"
                "|---|---|---|---:|---:|---|---|---|")
        body = [f"| {_cell(r.get('jobid'), 14)} | {_cell(r.get('job_name'))} | {_cell(r.get('custName'), 40)} | "
                f"{_n(r.get('qty1'))} | {_n(r.get('delivered') or 0)} | {_when(r.get('last_prod'), False)} | "
                f"{_cell(r.get('due1'), 10)} | {CUSTOMER_STAGE.get(r.get('stage'), '-')}"
                f"{' · เลยกำหนด' if r.get('late') else ''} |" for r in shown]
    elif kind == "repairs":
        # the title counts what was asked: "รายการ 15 จากทั้งหมด 827" sat over 133 open tickets
        total = repair_total(p, (data or {}).get("counts") or {})
        head = "| เลขที่ใบ | เครื่อง | อาการ | สถานะ | แจ้งเมื่อ |\n|---|---|---|---|---|"
        body = [f"| {_cell(r.get('ma_id'), 14)} | {_cell(r.get('machine_name') or r.get('machine_id'), 40)} | "
                f"{_cell(scrub_names(r.get('problem')), 80)} | {REPAIR_STAGE.get(r.get('stage'), '-')} | "
                f"{_when(r.get('notify_datetime'))} |" for r in shown]
    else:
        total = (data or {}).get("count") or len(rows)
        head = "| เลขงาน | ชื่องาน | ลูกค้า | สั่ง | ส่งแล้ว | กำหนดพิมพ์ | กำหนดส่ง |\n|---|---|---|---:|---:|---|---|"
        body = [f"| {_cell(r.get('jobid'), 14)} | {_cell(r.get('job_name'))} | {_cell(r.get('custName'), 40)} | "
                f"{_n(r.get('qty1'))} | {_n(r.get('delivered') or 0)} | {_cell(r.get('printDate'), 10)} | "
                f"{_cell(r.get('due1'), 10)} |" for r in shown]
    if total > len(shown):
        title = f"**รายการ {len(shown):,} จากทั้งหมด {total:,}**\n\n"
    else:
        title = f"**รายการทั้งหมด {total:,}**\n\n"
    return prefix + title + head + "\n" + "\n".join(body)


def _span(a: dt.date, b: dt.date) -> str:
    return _day(a) if a == b else f"{_day(a)} ถึง {_day(b)}"


def _pct(made, target) -> str:
    try:
        return f"{float(made) / float(target) * 100:,.1f}%" if float(target) > 0 else "-"
    except (TypeError, ValueError):
        return "-"


def _production_table(p: dict, data: dict) -> str:
    """Every planned machine-job row the question covers, as on the dashboard."""
    rows = data.get("rows") or []
    if not rows:
        return ""
    lim = p.get("limit")
    shown = rows[:lim] if lim else rows[:FULL_MAX]     # a week can hold 1,500+ rows (2026-12-03)
    many_days = len(data.get("days") or []) > 1
    title = (f"**รายการ {len(shown):,} จากทั้งหมด {len(rows):,}**" if len(rows) > len(shown)
             else f"**รายการทั้งหมด {len(rows):,}**")
    # what matters first — the chat box shows ~8 columns (prod 2026-12-03: 12 squeezed
    # columns split every word); shift, time and department scroll in on the right
    head = ("| " + ("วันที่ | " if many_days else "") + "เครื่อง | เลขงาน | ชื่องาน | สถานะ | เป้าหมาย | ผลิตได้ | % | "
            "เสีย | กะ | เวลา | แผนก |\n|" + ("---|" if many_days else "")
            + "---|---|---|---|---:|---:|---:|---:|---|---|---|")
    body = []
    for m in shown:
        pct = "⚠️ แผนน่าสงสัย" if m.get("suspect") else _pct(m.get("produced"), m.get("target"))
        start_t, upd = _cell(m.get("startTime"), 8), _cell(m.get("updatedAt"), 8)
        when = "-" if start_t == "-" else (start_t if upd in ("-", start_t) else f"{start_t}–{upd}")
        body.append("| " + (f"{m.get('date')} | " if many_days else "")
                    + f"{_cell(m.get('machine') or m.get('machineId'), 30)} | {_cell(m.get('jobNo'), 14)} | "
                    f"{_cell(m.get('jobName'))} | {PROD_STATUS_TH.get(m.get('status'), _cell(m.get('status'), 20))} | "
                    f"{_n(m.get('target'))} | {_n(m.get('produced'))} | {pct} | {_n(m.get('waste'))} | "
                    f"{_cell(m.get('shift'), 3)} | {when} | {_cell(m.get('dept'), 30)} |")
    return title + "\n\n" + head + "\n" + "\n".join(body)


def _by_week(by_day: list[tuple[str, int]], d_from: dt.date, d_to: dt.date) -> list[tuple[str, str, int]]:
    """(first day, last day, jobs) per Monday–Sunday week, clipped to the range asked."""
    weeks: dict[dt.date, int] = {}
    for d, n in by_day:
        try:
            day = dt.date.fromisoformat(str(d)[:10])
        except ValueError:
            continue
        monday = day - dt.timedelta(days=day.weekday())
        weeks[monday] = weeks.get(monday, 0) + n
    return [(_day(max(m, d_from)), _day(min(m + dt.timedelta(days=6), d_to)), n) for m, n in sorted(weeks.items())]


def _production_lines(p: dict, data: dict, kw: str) -> list[str]:
    days = data.get("days") or []
    shift = {"day": "กะกลางวัน", "night": "กะกลางคืน"}.get(data.get("shift") or "", "ทุกกะ")
    span = days[0]["date"] if len(days) == 1 else (f"{days[0]['date']} ถึง {days[-1]['date']}" if days else "-")
    t = data.get("total") or {}
    out = [f"เรื่อง: การผลิตตามแผนประจำวัน (ข้อมูลเดียวกับหน้า Production Dashboard ของ MI) · วันที่ {span} · {shift}{kw}",
           "(วันทำงานนับ 08:00 ถึง 08:00 ของวันถัดไป · หน่วยตามหน้า Dashboard คือ ชิ้น"
           + (f" · ข้อมูล ณ {days[-1].get('lastUpdate')}" if days and days[-1].get("lastUpdate") else "") + ")"]
    if data.get("cut_days"):
        out.append(f"(ช่วงที่ถามยาวเกิน {PROD_MAX_DAYS} วัน — ข้อมูลนี้คือ {PROD_MAX_DAYS} วันแรก ต้องบอกผู้ใช้)")
    if not days or not sum(d.get("plans") or 0 for d in days):
        out.append("(ไม่มีแผนการผลิตที่ตรงกับคำถามในช่วงนี้ — บอกผู้ใช้ตรง ๆ)")
        return out
    out += ["สรุป (เขียนเป็นข้อย่อย ข้อละบรรทัด):",
            f"- แผนการผลิตรวม: {_n(t.get('planTotal'))} ชิ้น",
            f"- ผลิตได้รวม: {_n(t.get('producedTotal'))} ชิ้น ({t.get('progressPct', 0):.2f}% ของแผน)",
            f"- ของเสียรวม: {_n(t.get('wasteTotal'))} ชิ้น ({t.get('wastePct', 0):.2f}%)",
            f"- จำนวนแผนงาน (เครื่อง × งาน): {sum(d.get('plans') or 0 for d in days):,}"]
    if len(days) == 1 and days[0].get("machinesTotal") is not None:
        d = days[0]
        out.append(f"- เครื่องที่มีแผนวันนี้ {d['machinesTotal']} เครื่อง: กำลังผลิต {d.get('machinesRunning')} · "
                   f"หยุด {d.get('machinesStopped')}")
    if len(days) > 1:
        out.append("แยกตามวัน (เขียนเป็นข้อย่อย ข้อละบรรทัด):")
        out += [f"- {d['date']}: แผน {_n(d['planTotal'])} · ผลิตได้ {_n(d['producedTotal'])} ({d['progressPct']:.2f}%) · "
                f"เสีย {_n(d['wasteTotal'])}" for d in days]
    out.append("สถานะของแผนงาน (เขียนเป็นข้อย่อย ข้อละบรรทัด):")
    out += [f"- {PROD_STATUS_TH.get(k, k)}: {data['status'][k]:,}" for k in PROD_STATUS_ORDER if data["status"].get(k)]
    out += [f"- {k}: {v:,}" for k, v in data["status"].items() if k not in PROD_STATUS_ORDER]
    if p.get("status") in PROD_STATUS_GROUPS:
        out.append(f"ผู้ใช้ถามเฉพาะสถานะ '{p['status']}': {len(data.get('rows') or [])} แผนงาน")
    out.append("แยกตามแผนก (เขียนเป็นข้อย่อย ข้อละบรรทัด):")
    out += [f"- {k}: {v['plans']} แผนงาน · ผลิตได้ {_n(v['producedTotal'])} จากแผน {_n(v['planTotal'])} "
            f"({v['progressPct']:.2f}%) · เสีย {_n(v['wasteTotal'])}" for k, v in data["depts"].items()]
    if data.get("stopped_hours"):
        out.append("เครื่องที่มีเวลาไม่ได้ผลิต (ชั่วโมง และสาเหตุ):")
        out += [f"- {n.get('date')} {n.get('machine')}: {n.get('hr')} ชม. ("
                + ", ".join(f"{r} {h} ชม." for r, h in (n.get("reasons") or {}).items()) + ")"
                for n in data["stopped_hours"][:30]]
    if data.get("alerts"):
        out.append("แจ้งเตือนบนหน้า Dashboard ตอนนี้:")
        out += [f"- {a.get('title')}: {scrub_names(re.sub(r'<[^>]+>', '', str(a.get('detail') or '')))}"
                for a in data["alerts"][:10]]
    if data.get("top_waste"):
        out.append("ของเสียสูงสุด: " + ", ".join(f"{w.get('machine')} {_n(w.get('waste'))} ชิ้น"
                                                for w in data["top_waste"][:5]))
    rows = data.get("rows") or []
    if len(rows) > MAX_ROWS:
        out.append("(ข้อมูลประกอบด้านล่างเป็นบางส่วน — เป็นข้อมูลภายใน ห้ามบอกผู้ใช้ว่าระบบแสดงหรือดึงได้แค่กี่รายการ "
                   "ตารางที่ระบบแนบมีครบ)")
    out += [f"- {m.get('date')} | {m.get('dept')} | {m.get('machine')} | {m.get('jobNo')} | {m.get('jobName') or '-'} | "
            f"กะ {m.get('shift')} | {PROD_STATUS_TH.get(m.get('status'), m.get('status'))} | เป้า {_n(m.get('target'))} | "
            f"ผลิตได้ {_n(m.get('produced'))} | เสีย {_n(m.get('waste'))} | เริ่ม {m.get('startTime')} | "
            f"อัปเดต {m.get('updatedAt')}" for m in rows[:MAX_ROWS]]
    return out


def ops_context(p: dict, data: dict, today: dt.date | None = None) -> str:
    d_from, d_to = effective_range(p, today or _bangkok_today())
    rng = f"{_day(d_from)} ถึง {_day(d_to)}"
    kw = f" · คำค้น: {p['keyword']}" if p.get("keyword") else ""
    lines = [_head()]
    rows = (data.get("rows") or [])[:MAX_ROWS]   # a full list goes to the table, not to the model
    if p.get("kind") in {"due", "overdue", "repairs", "customer", "production", "opened"} and data.get("rows"):
        if p.get("full_list"):
            lines.append("(ผู้ใช้ขอดูรายการทั้งหมด — ระบบจะแนบตารางครบทุกรายการต่อท้ายคำตอบให้เอง และผู้ใช้กดปุ่ม Excel "
                         "ใต้คำตอบเพื่อโหลดเป็นไฟล์ได้: ตอบสั้น ๆ ไม่เกิน 2 ประโยคว่ามีกี่รายการ ห้ามเขียนตาราง "
                         "ห้ามบอกว่าแสดงได้ไม่ครบ)")
        elif p.get("show_list", True):
            lines.append("(ระบบจะแนบตารางรายการต่อท้ายคำตอบให้เอง — ห้ามเขียนตารางหรือไล่รายการทีละรายการเอง "
                         "ให้เขียนแค่สรุป และไม่ต้องพูดถึงตารางในคำตอบ)")
        else:
            lines.append("(ผู้ใช้ไม่ได้ขอดูรายการ — ตอบเฉพาะสิ่งที่ถามจากคำตอบก่อนหน้าตรง ๆ ห้ามทวนคำตอบเดิมทั้งหมด "
                         "และไม่ต้องแสดงรายการหรือตาราง)")
    if p["kind"] in {"due", "overdue"}:
        what = ("งานที่เลยกำหนดส่งแล้วแต่ยอดที่ส่งแล้วยังไม่ครบตามจำนวนสั่ง (ยอดส่งแล้ว = ยอดที่มากกว่าระหว่างใบส่งของ"
                "กับพาเลทที่เบิกออกจากคลัง · ยังไม่ปิดงาน, ไม่รวมงานยกเลิก, ดูเฉพาะกำหนดส่งในช่วงนี้)"
                if p["kind"] == "overdue" else "งานที่ถึงกำหนดส่งลูกค้าในช่วงที่ถาม (ยังไม่ปิดงาน, ไม่รวมงานยกเลิก)")
        lines += [f"เรื่อง: {what}", f"ช่วงวันกำหนดส่ง: {rng}{kw}",
                  f"พบทั้งหมด: {data['count']} งาน"]
        if data["count"] > len(rows):
            # the model echoed this cap as "ตารางด้านล่างจะแสดง 40 งานแรก" over a 15-row table (2026-11-18)
            lines.append(f"(ข้อมูลประกอบด้านล่าง: {len(rows)} งานแรกตามวันกำหนดส่ง — เป็นข้อมูลภายใน "
                         "ห้ามบอกผู้ใช้ว่าระบบแสดงหรือดึงได้แค่กี่งาน ตารางที่ระบบแนบมีหัวตารางบอกจำนวนเอง)")
        # one item per line: a 29-day list on one line came back as one long "· a · b · c" bullet
        # (prod 2026-11-18); more than 10 days → by week
        if data.get("by_day"):
            if len(data["by_day"]) > 10:
                lines.append("จำนวนงานแยกตามสัปดาห์ของวันกำหนดส่ง (เขียนเป็นข้อย่อย ข้อละบรรทัด):")
                lines += [f"- {a} ถึง {b}: {n} งาน" for a, b, n in _by_week(data["by_day"], d_from, d_to)]
            else:
                lines.append("จำนวนงานแยกตามวันกำหนดส่ง (เขียนเป็นข้อย่อย ข้อละบรรทัด):")
                lines += [f"- {d}: {n} งาน" for d, n in data["by_day"]]
        if p["kind"] == "overdue" and data.get("no_record"):
            lines += ["สถานะบันทึกการส่ง (เขียนเป็นข้อย่อย ข้อละบรรทัด และต้องบอกผู้ใช้ข้อนี้ด้วย):",
                      f"- ไม่มีบันทึกการส่งในระบบเลย (ไม่มีทั้งใบส่งของและพาเลทที่เบิกออก): {data['no_record']} งาน — "
                      "ยืนยันไม่ได้ว่าค้างส่งจริง หรือส่งด้วยวิธีที่ระบบไม่ได้บันทึก",
                      f"- มีบันทึกการส่งแล้วแต่ยังไม่ครบ: {data['count'] - data['no_record']} งาน"]
        for r in rows:
            lines.append(f"- {r.get('jobid')} | {r.get('job_name') or '-'} | ลูกค้า: {r.get('custName') or '-'} | "
                         f"สั่ง {_n(r.get('qty1'))} | ส่งแล้ว {_n(r.get('delivered') or 0)} | "
                         f"กำหนดพิมพ์ {r.get('printDate') or '-'} | กำหนดส่ง {r.get('due1') or '-'}")
    elif p["kind"] == "customer":
        st = data.get("stages") or {}
        names = data.get("customers") or []
        lines += [f"เรื่อง: งานที่ยังไม่ปิดของลูกค้า/แบรนด์ \"{p.get('keyword')}\" (เปิดงานใน 240 วันล่าสุด, "
                  "ไม่รวมงานยกเลิก) · ยอดส่งแล้ว = ยอดที่มากกว่าระหว่างใบส่งของกับพาเลทที่เบิกออกจากคลัง",
                  f"พบทั้งหมด: {'อย่างน้อย ' if data.get('capped') else ''}{data['count']} งาน"]
        if data["count"] > len(rows):
            lines.append(f"(ข้อมูลประกอบด้านล่าง: {len(rows)} งานแรก งานที่ยังส่งไม่ครบก่อน ตามวันกำหนดส่ง — "
                         "เป็นข้อมูลภายใน ห้ามบอกผู้ใช้ว่าระบบแสดงหรือดึงได้แค่กี่งาน ตารางที่ระบบแนบมีหัวตารางบอกจำนวนเอง)")
        if not data["count"]:
            lines.append("(ไม่พบงานที่ยังไม่ปิด — ลูกค้านี้อาจไม่มีงานค้าง หรือชื่อที่ถามไม่ตรงกับชื่อในระบบ: "
                         "บอกผู้ใช้ทั้งสองความเป็นไปได้)")
        if len(names) > 1:
            lines.append("คำค้นตรงกับลูกค้าหลายราย (ต้องบอกผู้ใช้): "
                         + ", ".join(f"{n} {k} งาน" for n, k in names[:8]))
        if data["count"]:
            todo = data["count"] - st.get("shipped", 0)
            lines.append("สถานะ (เขียนเป็นข้อย่อย ข้อละบรรทัด ตามนี้ — เริ่มจากงานที่ยังส่งไม่ครบ):")
            lines.append(f"- ยังส่งไม่ครบ: {todo} งาน")
            lines += [f"  - {CUSTOMER_STAGE[s]}: {st[s]} งาน" for s in CUSTOMER_STAGES[:3] if st.get(s)]
            if data.get("late"):
                lines.append(f"  - ในจำนวนนี้เลยกำหนดส่งแล้ว: {data['late']} งาน")
            if st.get("shipped"):
                lines.append(f"- ส่งครบแล้ว แต่ยังไม่ได้ปิดงานในระบบ MI: {st['shipped']} งาน")
        for r in rows:
            lines.append(f"- {r.get('jobid')} | {r.get('job_name') or '-'} | ลูกค้า: {r.get('custName') or '-'} | "
                         f"สั่ง {_n(r.get('qty1'))} | ส่งแล้ว {_n(r.get('delivered') or 0)} | "
                         f"ผลิตล่าสุด {_when(r.get('last_prod'), False)} | กำหนดส่ง {r.get('due1') or '-'} | "
                         f"สถานะ: {CUSTOMER_STAGE.get(r.get('stage'), '-')}{' (เลยกำหนด)' if r.get('late') else ''}")
    elif p["kind"] == "production":
        lines += _production_lines(p, data, kw)
    elif p["kind"] == "opened":
        lines += [f"เรื่อง: งานที่เปิดใหม่ในระบบ MI (ตามวันที่สร้างงาน) · ช่วง: {rng}{kw} "
                  "· ไม่รวมเลขประเมินราคา (เลข 26xxxxxx ไม่ใช่งาน)",
                  f"พบทั้งหมด: {data['count']} งาน"
                  + (f" (ในจำนวนนี้ยกเลิกแล้ว {data['cancelled']} งาน)" if data.get("cancelled") else "")]
        if not data["count"]:
            lines.append("(ไม่มีงานเปิดใหม่ในช่วงนี้ตามเงื่อนไข — บอกผู้ใช้ตรง ๆ)")
        if len(data.get("by_day") or []) > 1:
            lines.append("แยกตามวันที่เปิด (เขียนเป็นข้อย่อย ข้อละบรรทัด):")
            lines += [f"- {d}: {n} งาน" for d, n in data["by_day"]]
        if data.get("by_customer"):
            bc = data["by_customer"]
            lines.append(f"ลูกค้า: {len(bc)} ราย (ระบบแนบตารางแยกตามลูกค้าครบทุกรายต่อท้ายให้เอง — ในคำตอบบอกจำนวนงาน"
                         "และจำนวนลูกค้า ไม่ต้องไล่รายชื่อลูกค้า และห้ามเลือกเฉพาะรายที่มากที่สุด เว้นแต่ผู้ใช้ถาม)")
            lines += [f"- {c}: {n} งาน" for c, n in bc[:MAX_ROWS]]
        if data["count"] > len(rows):
            lines.append(f"(ข้อมูลประกอบด้านล่าง: {len(rows)} งานแรก — เป็นข้อมูลภายใน ห้ามบอกผู้ใช้ว่าระบบแสดงหรือ"
                         "ดึงได้แค่กี่งาน ตารางที่ระบบแนบมีครบ)")
        for r in rows:
            lines.append(f"- {r.get('jobid')} | {r.get('job_name') or '-'} | ลูกค้า: {r.get('custName') or '-'} | "
                         f"สั่ง {_n(r.get('qty1'))} | กำหนดส่ง {r.get('due1') or '-'} | เปิด {_when(r.get('createDate'))}"
                         f"{' | ยกเลิกแล้ว' if r.get('cancelled') else ''}")
    elif p["kind"] == "repairs":
        c = data["counts"]
        open_n = sum(c.get(s, 0) for s in OPEN_STAGES)
        lines += [f"เรื่อง: ใบแจ้งซ่อมเครื่องจักร · ช่วงวันที่แจ้ง: {rng}{kw}",
                  f"ใบที่แจ้งในช่วงนี้ทั้งหมด: {sum(c.values())} ใบ",
                  "สถานะ (เขียนเป็นข้อย่อย ข้อละบรรทัด ตามนี้):",
                  f"- ยังไม่เสร็จ: {open_n} ใบ"]
        lines += [f"  - {REPAIR_STAGE[s]}: {c[s]} ใบ" for s in OPEN_STAGES if c.get(s)]
        lines += [f"- ซ่อมเสร็จแล้ว: {c.get('done', 0)} ใบ", f"- ยกเลิก: {c.get('cancelled', 0)} ใบ"]
        if c.get("rejected"):
            lines.append(f"- ไม่อนุมัติ: {c['rejected']} ใบ (หัวหน้าไม่อนุมัติให้ซ่อม จึงไม่นับเป็นงานค้าง)")
        if p.get("status") in {"open", "done", "cancelled"}:
            label = {"open": "ยังไม่เสร็จ", "done": "ซ่อมเสร็จแล้ว", "cancelled": "ยกเลิก"}[p["status"]]
            shown = repair_total(p, c)
            lines.append(f"ผู้ใช้ถามเฉพาะใบที่{label}: {shown} ใบ")
            if shown > len(rows):
                lines.append(f"(ข้อมูลประกอบด้านล่าง: {len(rows)} ใบล่าสุด — เป็นข้อมูลภายใน "
                             "ห้ามบอกผู้ใช้ว่าระบบแสดงหรือดึงได้แค่กี่ใบ ตารางที่ระบบแนบมีหัวตารางบอกจำนวนเอง)")
        for r in rows:
            lines.append(
                f"- {r.get('ma_id')} | แจ้ง {_when(r.get('notify_datetime'))} | เครื่อง: {r.get('machine_name') or r.get('machine_id') or '-'}"
                f" | สถานะ: {REPAIR_STAGE.get(r.get('stage'), '-')}"
                f" | เสร็จ: {_when(r.get('ma_complete_date'))} | ต้องการให้เสร็จ: {_when(r.get('need_datetime'))}"
                f" | อาการ: {scrub_names(r.get('problem'))} | การแก้ไข: {scrub_names(r.get('solution'))}")
    else:
        s, dfx = data["summary"], data.get("defects") or {}
        lines += [f"เรื่อง: ผลตรวจ QC · ช่วงวันที่: {rng}{kw}",
                  "สรุปผลตรวจ (เขียนเป็นข้อย่อย ข้อละบรรทัด):",
                  f"- ตรวจ {s.get('inspections') or 0} ครั้ง จาก {s.get('jobs') or 0} งาน",
                  # "(ตามเกณฑ์ AQL)" led to "งานส่วนใหญ่ผ่านเกณฑ์ AQL" — there is no lot verdict (2026-11-19)
                  f"- สุ่มตรวจรวม {_n(s.get('checked'))} ชิ้น (ขนาดตัวอย่างตามตาราง AQL)",
                  f"- ชิ้นที่ไม่ผ่าน (พบข้อบกพร่องร้ายแรง major): {_n(s.get('failed'))} ชิ้น "
                  f"ใน {s.get('failed_inspections') or 0} ครั้งที่ตรวจ"]
        if dfx.get("minor"):
            lines.append(f"- ข้อบกพร่องเล็กน้อย (minor) ที่บันทึกไว้: {_n(dfx.get('minor'))} จุด — ไม่นับเป็นชิ้นไม่ผ่าน")
        if data["problems"]:
            lines.append("ปัญหาที่พบบ่อย (จำนวนครั้งที่พบ):")
            lines += [f"- {r.get('problem_name') or 'อื่นๆ'}: {r.get('times')} ครั้ง (major {r.get('major') or 0}, "
                      f"minor {r.get('minor') or 0})" for r in data["problems"]]
        if data["jobs"]:
            lines.append("งานที่มีชิ้นไม่ผ่านมากที่สุด:")
            lines += [f"- {r.get('job_id')} ({r.get('job_name') or '-'}): ตรวจ {r.get('inspections')} ครั้ง, "
                      f"ไม่ผ่าน {_n(r.get('failed'))} ชิ้น" for r in data["jobs"]]
    return "\n".join(lines)

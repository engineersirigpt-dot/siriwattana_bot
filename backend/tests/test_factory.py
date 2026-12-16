"""
Live MI job system (on .19 via OPENQUERY) — job status / production / delivery
/ QC by job number, due dates, machine repairs, QC overview. Offline: the DB
session and the AI planner/answer are faked.
"""

import datetime as dt
import json
from decimal import Decimal

import pytest

import factory as fx
import linsip
import main
import priced_jobs as pj
from tests.test_v4_glue import pipe, post, stream  # noqa: F401  (pipe is a fixture)

REAL_IS = main._is_factory_query
REAL_TRY = main._try_factory_answer
TODAY = dt.date(2026, 11, 18)  # a Wednesday

MASTER = {"jobid": "J52600854", "job_name": "สมุดบันทึก ธกส ปี 2570", "custid": "C2010218",
          "custName": "ธนาคารเพื่อการเกษตรและสหกรณ์การเกษตร", "qty1": 229430,
          "createDate": dt.datetime(2026, 10, 1, 19, 34), "artworkDate": "2026-10-01", "ok1": "2026-10-06",
          "printDate": "2026-10-07", "due1": "2026-10-26", "cancelJob": 0, "deleteJob": 0, "parent_jobid": None,
          "rfq_mi2": None}


def overview(**over):
    o = {"found": True, "job": "J52600854", "master": dict(MASTER), "closed": [],
         "plan": [{"machine_id": "3423", "machine_name": "L444APC", "plan_date": "2026-11-05"},
                  {"machine_id": "3423", "machine_name": "L444APC", "plan_date": "2026-11-12"}],
         "production": [{"machine_id": "28140001", "machine_name": "CTP 1", "sheets": 23,
                         "first_start": dt.datetime(2026, 10, 12, 20, 5), "last_end": dt.datetime(2026, 11, 14, 13, 39),
                         "qty": 12, "waste": 133}],
         "requests": [{"n": 20, "qty": Decimal("2350"), "first_date": dt.datetime(2026, 10, 26, 13, 30),
                       "last_date": dt.datetime(2026, 11, 30)}],
         "upcoming": [{"delivery_date": dt.datetime(2026, 11, 30), "qty": Decimal("500")}],
         "delivered": [{"dockets": 20, "qty": Decimal("2350"), "first_date": dt.datetime(2026, 11, 4, 13, 10),
                        "last_date": dt.datetime(2026, 11, 6, 14, 53)}],
         "pallets": [{"pallets": 52, "pieces": Decimal("42820"), "last_product_date": dt.date(2026, 11, 18),
                      "received": 32, "issued": 24}],
         "qc": [{"inspections": 10, "checked": 4300, "failed": 14, "first_date": dt.datetime(2026, 11, 11),
                 "last_date": dt.datetime(2026, 11, 15)}],
         "qc_problems": [{"problem_name": "ปกยับ / ปกเป็นรอย", "major": 1, "minor": 6}],
         "checklists": [{"n": 10, "approved": 9, "last_date": dt.date(2026, 10, 22)}]}
    o.update(over)
    return o


# ── job numbers ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("q,job", [
    ("J52600854 ถึงไหนแล้ว", "J52600854"), ("j82602753 ส่งยัง", "J82602753"),
    ("งาน 26110209 ส่งของหรือยัง", "26110209"), ("เลขงาน 26110096-1 ปิดงานยัง", "26110096-1"),
    ("job 26090450-1 qc ผ่านไหม", "26090450-1"),
])
def test_job_numbers_are_found(q, job):
    assert fx.extract_job(q) == job


@pytest.mark.parametrize("q", ["โทร 0812345678 ได้ไหม", "ยอดขาย 26110209 บาท", "E26110001 ราคาเท่าไหร่", "สวัสดี"])
def test_other_numbers_are_not_jobs(q):
    assert fx.extract_job(q) is None


def test_values_put_into_sql_are_made_safe():
    assert fx.safe_job("J52600854") == "J52600854"
    assert fx.safe_job("J1'; DROP TABLE mi--") is None
    assert fx.safe_keyword("AROMA'; DROP TABLE x--%_[") == "AROMA DROP TABLE x--"
    assert fx.safe_keyword("เครื่อง L444APC (ตัวที่ 2)") == "เครื่อง L444APC (ตัวที่ 2)"
    assert fx.safe_keyword("  ") is None
    # "ใบแจ้งซ่อมรหัสอนุมัติ 3" → keyword "3" filtered every ticket holding a 3 (prod 2026-11-19)
    assert fx.safe_keyword("3") is None and fx.safe_keyword("12") is None and fx.safe_keyword("ก") is None
    assert fx.safe_keyword("3826") == "3826" and fx.safe_keyword("L4") == "L4" and fx.safe_keyword("ปก") == "ปก"


def test_openquery_wrapping_doubles_quotes(monkeypatch):
    s = fx._Session()
    s.direct = False
    got = []

    class Cur:
        def execute(self, sql):
            got.append(sql)

        def fetchall(self):
            return []

    s.cur = Cur()
    s.run("SELECT 1 FROM mi.dbo.mi WHERE jobid = 'J52600854' AND job_name LIKE N'%กล่อง%'")
    assert got[0] == ("SELECT * FROM OPENQUERY([192.168.5.19], 'SELECT 1 FROM mi.dbo.mi WHERE jobid = ''J52600854'' "
                      "AND job_name LIKE N''%กล่อง%''')")


def test_job_queries_use_indexes_bounds_and_no_personal_columns():
    qs = fx.job_queries("J52600854")
    assert "WHERE m.jobid = 'J52600854'" in qs["master"]
    assert "header_jobid = 'J52600854'" in qs["production"] and "plan_id IN" in qs["production"]
    # hand work and packing time sheets hang off their own plans (H15 3,700 on J82601825 was missed, 2026-11-18)
    assert "handwork_plan_id IN (SELECT id FROM mi.dbo.Si_jobopen_man WITH (NOLOCK) WHERE JobID = 'J52600854')"         in qs["production"]
    assert "packing_plan_id IN (SELECT id FROM mi.dbo.Si_jobopen_packing WITH (NOLOCK) WHERE jobID = 'J52600854')"         in qs["production"]
    assert "issued_pieces" in qs["pallets"]
    # QC_MASTER is small: no "newest 20,000" window (it missed part of 2026, 2026-11-19)
    assert "MAX(qc_head_id)" not in qs["qc"] and "MAX(qc_detail_id)" not in qs["qc_problems"]
    assert "failed_inspections" in qs["qc"]
    assert "ISNULL(k.canceled, 0) = 0" in qs["delivered"]
    every = " ".join(qs.values()).lower()
    for col in ("contact", "emp_id", "worker", "address", "destination", "price", "wage", "remark"):
        assert col not in every, col


def test_due_overdue_repair_and_qc_queries():
    rows, by_day = fx.due_queries({"kind": "due", "date_from": dt.date(2026, 11, 16), "date_to": dt.date(2026, 11, 22),
                                   "keyword": "ธกส'; --"}, TODAY)
    assert "m.due1 >= '2026-11-16'" in rows and "m.due1 <= '2026-11-22'" in rows
    assert "N'%ธกส --%'" in rows and "';" not in rows.split("N'%")[1]
    assert "NOT EXISTS (SELECT 1 FROM mi.dbo.mi_close_job" in rows and "GROUP BY m.due1" in by_day
    assert "m.job_name NOT LIKE N'%ยกเลิก%'" in rows      # renamed "ยกเลิก …" jobs are cancelled in practice
    # estimates sit in mi beside jobs and are never closed: 543 of 667 "overdue" were estimates (2026-12-03)
    assert "ISNULL(m.docType, '') <> 'est'" in rows and "ISNULL(m.docType, '') <> 'est'" in by_day
    rows, _ = fx.due_queries({"kind": "overdue"}, TODAY)
    # only due dates in the last 30 days: years-old due dates on recent jobs are data-entry noise
    assert "m.due1 >= '2026-10-19'" in rows and "m.due1 <= '2026-11-17'" in rows
    # shipped = the larger of the dockets (cancelled out) and the FG pallets issued: three closed jobs
    # checked on 2026-11-18 had no docket at all, their pallets issued for exactly the ordered qty
    assert ("CASE WHEN ISNULL(x.delivered, 0) > ISNULL(f.issued, 0) THEN ISNULL(x.delivered, 0) "
            "ELSE ISNULL(f.issued, 0) END < m.qty1") in rows
    assert "ISNULL(k.canceled, 0) = 0" in rows and "fp.issue_status = 1" in rows
    rows, counts = fx.repair_queries({"kind": "repairs", "status": "open"}, TODAY)
    # open: last 90 days, and not the tickets a head rejected (they keep ma_status 0, ~1,900 since 2014)
    assert "r.ma_status = 0 AND ISNULL(r.approve_status, 0) <> 2" in rows and "r.notify_datetime >= '2026-08-20'" in rows
    assert "COLLATE DATABASE_DEFAULT" in rows and "emp" not in rows and "GROUP BY CASE WHEN r.ma_status = 1" in counts
    assert "AND ISNULL(r.approve_status, 0) <> 2" not in counts       # counts cover every stage in the period
    assert "WHEN r.approve_status = 1 AND ISNULL(r.assign_status, 0) = 0 THEN 'wait_assign'" in rows
    summary, problems, jobs, defects = fx.qc_queries({"kind": "qc", "date_from": dt.date(2026, 11, 1)}, TODAY)
    assert "h.qc_datetime >= '2026-11-01'" in summary and "MAX(qc_head_id)" not in problems + summary + jobs
    assert "SUM(d.minor_count) AS minor" in defects and "h.qc_datetime >= '2026-11-01'" in defects


# ── planner ─────────────────────────────────────────────────────────────────

def test_plan_is_cleaned_and_dates_anchor_on_bangkok_week():
    assert fx._clean_plan({"kind": "none"}) is None
    p = fx._clean_plan({"kind": "repairs", "date_from": "2026-11-30", "date_to": "2026-11-01",
                        "keyword": "L444'%", "status": "weird"})
    assert (p["date_from"], p["date_to"], p["keyword"], p["status"]) == (
        dt.date(2026, 11, 1), dt.date(2026, 11, 30), "L444", "any")
    a = fx._date_anchors(TODAY)
    assert "สัปดาห์นี้ = 2026-11-16 ถึง 2026-11-22" in a and "สัปดาห์หน้า = 2026-11-23 ถึง 2026-11-29" in a
    assert "เดือนนี้ = 2026-11-01 ถึง 2026-11-30" in a


@pytest.mark.parametrize("q", ["วันนี้มีงานไหนผลิตบ้าง", "เมื่อวานเครื่อง L444 ผลิตอะไร ได้กี่ชิ้น",
                               "พรุ่งนี้มีแผนผลิตอะไรบ้าง", "สัปดาห์นี้เครื่องไหนเดินงานอะไร"])
def test_production_questions_reach_the_planner(q):
    # prod 2026-12-03: "วันนี้มีงานไหนผลิตบ้าง" went to the plain AI, which asked back and suggested an "ERP/MES"
    assert fx.mentions_ops(q) and not fx.looks_like_job_followup(q)


def _dash_day(day, shift=None):
    """A day as the Production Dashboard API gives it (2026-12-03 shape)."""
    rows = [
        {"machine": "L444SP", "machineId": "3424", "status": "Running", "jobNo": "J12600162", "jobName": "Cedon Notebook",
         "ae": "คุณเอ", "workers": ["ช่างบี"], "shift": 1, "target": 29000, "produced": 20000, "waste": 200,
         "startTime": "08:42", "updatedAt": "12:49", "suspect": False, "part": ""},
        {"machine": "L444SP", "machineId": "3424", "status": "NotStarted", "jobNo": "J12600164", "jobName": "Cedon Booklet",
         "ae": "คุณเอ", "workers": [], "shift": 2, "target": 13200, "produced": 0, "waste": 0,
         "startTime": "-", "updatedAt": "-", "suspect": False, "part": ""},
        {"machine": "WEB 35K6", "machineId": "3816", "status": "Stop", "jobNo": "J52600593", "jobName": "Catalog",
         "ae": "คุณซี", "workers": ["ช่างดี"], "shift": 1, "target": 213069, "produced": 0, "waste": 0,
         "startTime": "12:34", "updatedAt": "12:57", "suspect": False, "part": ""},
        {"machine": "LS440", "machineId": "3409", "status": "Finish", "jobNo": "J82602903", "jobName": "Tray",
         "ae": "คุณอี", "workers": [], "shift": 1, "target": 5, "produced": 3000, "waste": 10,
         "startTime": "08:00", "updatedAt": "09:00", "suspect": True, "part": ""}]
    return {"date": day.isoformat(), "lastUpdate": "14:02:10",
            "summary": {"machinesRunning": 1, "machinesStopped": 1, "machinesTotal": 3},
            "departments": [{"id": "T35", "name": "Sheet", "machines": [dict(rows[0]), dict(rows[1]), dict(rows[3])]},
                            {"id": "T34", "name": "Web", "machines": [dict(rows[2])]}],
            "nonProduction": [{"machine": "L444APC", "hr": 8, "reasons": {"Breakdown": 8}}],
            "alerts": [{"level": "red", "title": "เครื่องหยุด 1 เครื่อง", "detail": "WEB 35K6"},
                       {"level": "green", "title": "เป้าหมายของเสียไม่เกิน 1.00%", "detail": "ปัจจุบัน <b>0.81%</b>"}],
            "topWaste": [{"machine": "L444SP", "waste": 200}]}


def test_production_reads_the_dashboard(monkeypatch):
    # "เอามาตอบให้ตรง" (2026-12-03): production answers come from the MI Production Dashboard's own API
    calls = []
    monkeypatch.setattr(fx, "dashboard_day", lambda day, shift=None: calls.append((day, shift)) or _dash_day(day))
    today = dt.date(2026, 12, 3)
    d = fx.production({"kind": "production", "keyword": None, "status": "any"}, today)
    assert calls == [(today, None)] and len(d["rows"]) == 4
    # the summary is the sum of the rows; a "suspect" plan (target keyed too small) is left out of the plan total
    assert d["total"]["planTotal"] == 29000 + 13200 + 213069 and d["total"]["producedTotal"] == 23000
    assert d["status"] == {"Running": 1, "NotStarted": 1, "Stop": 1, "Finish": 1}
    assert [a["title"] for a in d["alerts"]] == ["เครื่องหยุด 1 เครื่อง"]          # red/amber only
    # a machine, a status, a shift, a week
    one = fx.production({"kind": "production", "keyword": "L444", "status": "any"}, today)
    assert [m["jobNo"] for m in one["rows"]] == ["J12600162", "J12600164"] and one["total"]["producedTotal"] == 20000
    assert [n["machine"] for n in one["stopped_hours"]] == ["L444APC"]
    stopped = fx.production({"kind": "production", "keyword": None, "status": "stopped"}, today)
    assert [m["jobNo"] for m in stopped["rows"]] == ["J52600593"] and stopped["total"]["producedTotal"] == 23000
    calls.clear()
    fx.production({"kind": "production", "shift": "night", "date_from": dt.date(2026, 11, 30),
                   "date_to": dt.date(2026, 12, 6)}, today)
    assert len(calls) == 7 and calls[0] == (dt.date(2026, 11, 30), "night")
    calls.clear()
    long = fx.production({"kind": "production", "date_from": dt.date(2026, 11, 1), "date_to": dt.date(2026, 11, 30)}, today)
    assert len(calls) == fx.PROD_MAX_DAYS and long["cut_days"] == 23
    p = fx._clean_plan({"kind": "production", "status": "stopped", "shift": "night"})
    assert (p["kind"], p["status"], p["shift"]) == ("production", "stopped", "night")
    assert fx._clean_plan({"kind": "repairs", "status": "stopped"})["status"] == "any"


def test_production_drops_names(monkeypatch):
    # the operators (workers) and AE are named in the dashboard data — dropped on arrival
    import io as _io
    import json as _json

    class R(_io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    seen = []
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda url, timeout=0: seen.append(url) or R(_json.dumps(_dash_day(dt.date(2026, 12, 3))).encode()))
    d = fx.dashboard_day(dt.date(2026, 12, 3), "day")
    assert seen == [fx.DASHBOARD_URL + "?date=2026-12-03&shift=day"]
    rows = [m for dep in d["departments"] for m in dep["machines"]]
    assert rows and not any("workers" in m or "ae" in m for m in rows) and rows[0]["dept"] == "Sheet"


def test_production_answer(monkeypatch):
    monkeypatch.setattr(fx, "dashboard_day", lambda day, shift=None: _dash_day(day))
    today = dt.date(2026, 12, 3)
    p = {"kind": "production", "keyword": None, "status": "any", "show_list": True}
    d = fx.production(p, today)
    text = fx.ops_context(p, d, today=today)
    assert "ข้อมูลเดียวกับหน้า Production Dashboard ของ MI" in text and "วันทำงานนับ 08:00 ถึง 08:00" in text
    assert "- แผนการผลิตรวม: 255,269 ชิ้น\n- ผลิตได้รวม: 23,000 ชิ้น (9.01% ของแผน)" in text
    assert "- เครื่องที่มีแผนวันนี้ 3 เครื่อง: กำลังผลิต 1 · หยุด 1" in text
    assert "- กำลังผลิต: 1\n- หยุดเครื่อง: 1\n- ยังไม่เริ่ม: 1\n- เสร็จสิ้น: 1" in text
    assert "- 2026-12-03 L444APC: 8 ชม. (Breakdown 8 ชม.)" in text and "- เครื่องหยุด 1 เครื่อง: WEB 35K6" in text
    assert "คุณเอ" not in text and "ช่างบี" not in text
    table = fx.ops_table(p, d)
    # the columns that matter first: the chat box shows about eight (prod 2026-12-03)
    assert table.startswith("**รายการทั้งหมด 4**\n\n| เครื่อง | เลขงาน | ชื่องาน | สถานะ | เป้าหมาย | ผลิตได้ | % | เสีย |")
    assert "| L444SP | J12600162 | Cedon Notebook | กำลังผลิต | 29,000 | 20,000 | 69.0% | 200 | 1 | 08:42–12:49 | Sheet |" in table
    assert "| L444SP | J12600164 | Cedon Booklet | ยังไม่เริ่ม | 13,200 | 0 | 0.0% | 0 | 2 | - | Sheet |" in table
    assert "| ⚠️ แผนน่าสงสัย |" in table
    week = fx.production(dict(p, date_from=dt.date(2026, 11, 30), date_to=dt.date(2026, 12, 1)), today)
    assert fx.ops_table(p, week).split("\n")[2].startswith("| วันที่ | เครื่อง |")
    assert "- 2026-11-30: แผน 255,269 · ผลิตได้ 23,000 (9.01%) · เสีย 210" in fx.ops_context(p, week, today=today)


@pytest.mark.parametrize("q", ["สัปดาห์นี้มีงานต้องส่งกี่งาน", "งานไหนเลยกำหนดส่งบ้าง", "เครื่องไหนค้างซ่อมอยู่",
                               "เดือนนี้ QC เจอปัญหาอะไรบ่อย", "งานของลูกค้า IMAGO ถึงไหนบ้าง",
                               "ลูกค้าโชติวัฒน์มีงานค้างอะไรบ้าง", "งาน Weber ตอนนี้เป็นยังไง",
                               "งานของบริษัทสยามยีเอส ถึงไหนแล้ว"])
def test_ops_questions_reach_the_planner(q):
    assert fx.mentions_ops(q)


def test_ordinary_questions_do_not():
    assert not fx.mentions_ops("สวัสดีครับ วันนี้อากาศดีไหม")
    assert not fx.mentions_ops("ช่วยสรุปงานของฉันหน่อย")       # not every "งานของ…": each match is a planner call


def test_customer_plan_needs_a_name_and_leaves_prices_alone(monkeypatch):
    assert fx._clean_plan({"kind": "customer", "keyword": None}) is None
    assert fx._clean_plan({"kind": "customer", "keyword": "3"}) is None       # a tiny keyword matches everything
    assert fx._clean_plan({"kind": "customer", "keyword": "IMAGO"})["keyword"] == "IMAGO"
    raw = json.dumps({"kind": "customer", "keyword": "AROMA"})
    monkeypatch.setattr(fx, "_plan_cached", lambda q, prev, today: (raw, "{}"))
    assert fx.plan("งานของลูกค้า AROMA ถึงไหนบ้าง")[0]["kind"] == "customer"
    # an estimate question goes on to the priced-jobs lookup, whatever the planner said
    assert fx.plan("งานของลูกค้า AROMA เคาะราคาแล้วกี่งาน")[0] is None


def test_customer_query():
    sql = fx.customer_query({"kind": "customer", "keyword": "IMAGO'; --"}, TODAY)
    assert "c.custName LIKE N'%IMAGO --%'" in sql and "m.job_name LIKE N'%IMAGO --%'" in sql
    assert f"SELECT TOP {fx.FULL_MAX} " in sql                     # every open job: the stage counts come from them
    assert "NOT EXISTS (SELECT 1 FROM mi.dbo.mi_close_job" in sql and "m.job_name NOT LIKE N'%ยกเลิก%'" in sql
    assert "ISNULL(k.canceled, 0) = 0" in sql and "fp.issue_status = 1" in sql
    # production as in the single-job lookup: job, machine plan, handwork and packing time sheets
    assert "header_jobid = m.jobid" in sql and "machine_planning" in sql
    assert "Si_jobopen_man" in sql and "Si_jobopen_packing" in sql
    assert "m.due1 < '2026-11-18'" in sql and "THEN 'shipped'" in sql and "'not_started'" in sql
    assert "ISNULL(m.docType, '') <> 'est'" in sql      # 637 of สยามยีเอส's 932 "open jobs" were estimates
    assert "ORDER BY CASE WHEN m.qty1 > 0 AND CASE WHEN ISNULL(x.delivered" in sql   # fully shipped ones last
    assert fx.customer_query({"kind": "customer", "keyword": None}, TODAY) is None


def test_customer_jobs_are_counted_by_stage(monkeypatch):
    rows = [{"jobid": "J1", "custName": "IMAGO A ", "stage": "producing", "late": 1},
            {"jobid": "J2", "custName": "IMAGO A", "stage": "shipped", "late": 0},
            {"jobid": "J3", "custName": "IMAGO B", "stage": "producing", "late": 0}]

    class S:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def run(self, sql):
            return rows

    monkeypatch.setattr(fx, "session", S)
    d = fx.customer_jobs({"kind": "customer", "keyword": "IMAGO"}, TODAY)
    assert d["count"] == 3 and d["stages"] == {"producing": 2, "shipped": 1} and d["late"] == 1
    assert d["customers"] == [("IMAGO A", 2), ("IMAGO B", 1)] and d["capped"] is False


# ── context text ────────────────────────────────────────────────────────────

def test_job_context_tells_the_whole_story():
    text = fx.job_context(overview())
    for part in ("J52600854", "ธนาคารเพื่อการเกษตร", "229,430", "วันกำหนดส่งลูกค้า: 2026-10-26", "ยังไม่ปิดงาน",
                 "L444APC: 2026-11-05 ถึง 2026-11-12 (2 รอบ)", "CTP 1", "- ตามใบส่งของ: 20 ใบ รวม 2,350",
                 "คงเหลือตามจำนวนสั่ง 227,080", "นัดส่งที่ยังไม่ถึง: 2026-11-30 จำนวน 500", "52 พาเลท",
                 "QC: ตรวจ 10 ครั้ง", "ปกยับ", "checklist QC หน้าเครื่อง: 10 ใบ"):
        assert part in text, part
    closed = fx.job_context(overview(closed=[{"created": dt.datetime(2026, 11, 16, 20, 7), "job_qty": 6000}],
                                     master=dict(MASTER, cancelJob=1)))
    assert "ปิดงานแล้ว: ใช่ เมื่อ 2026-11-16 20:07" in closed and "ยกเลิกงานแล้ว" in closed
    # shipped on pallets with no docket: not "ยังไม่ได้ส่ง"
    fg = fx.job_context(overview(delivered=[{"dockets": 0, "qty": None}],
                                 pallets=[{"pallets": 2, "pieces": 7000, "issued": 2, "issued_pieces": 6000}]))
    assert "ส่งของแล้ว (ใช้ยอดที่มากกว่าระหว่างใบส่งของกับพาเลทที่เบิกออกจากคลัง): 6,000" in fg
    assert "พาเลทสินค้าสำเร็จรูปที่เบิกออกจากคลัง: 2 พาเลท รวม 6,000 ชิ้น" in fg
    assert "ห้ามตอบว่ายังไม่ได้ส่งของ" in fg and "คงเหลือตามจำนวนสั่ง 223,430" in fg
    bare = fx.job_context(overview(plan=[], production=[], qc=[{}], pallets=[{}], checklists=[{}]))
    assert "แผนเครื่องจักร: ยังไม่มี" in bare and "บันทึกการผลิตจริง: ยังไม่มี" in bare and "QC: ยังไม่มีผลตรวจ" in bare
    assert "ไม่พบเลขงาน J99999999" in fx.job_context({"found": False, "job": "J99999999"})


class FakeMI:
    """A session that answers by the job number in the SQL."""
    def __init__(self, masters, opened):
        self.masters, self.opened, self.sql = masters, opened, []

    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, sql):
        self.sql.append(sql)
        for job, master in self.masters.items():
            if f"WHERE m.jobid = '{job}'" in sql:
                return [master]
            if f"m.jobid_rfqReference = '{job}'" in sql:
                return [{"jobid": j} for j in self.opened.get(job, [])]
        return []


def test_an_estimate_number_leads_to_the_job_opened_from_it(monkeypatch):
    est = dict(MASTER, jobid="26120037", docType="est")
    job = dict(MASTER, jobid="J82602903", docType="job", est_ref="26120037")
    mi = FakeMI({"26120037": est, "J82602903": job}, {"26120037": ["J82602903"]})
    monkeypatch.setattr(fx, "session", mi)
    o = fx.job_overview("26120037")
    assert o["master"]["jobid"] == "J82602903" and o["from_est"] == {"est": "26120037", "jobs": ["J82602903"]}
    assert not any("timesheet" in q and "'26120037'" in q for q in mi.sql)   # no job queries for the estimate
    text = fx.job_context(o)
    assert "ผู้ใช้ถามเลข 26120037 ซึ่งเป็นเลขประเมินราคา (เอกสาร est) ไม่ใช่เลขงานผลิต" in text
    assert "เปิดเป็นงานผลิต J82602903 แล้ว" in text and "เปิดจากเลขประเมินราคา" not in text
    # the job itself names its estimate
    assert "เปิดจากเลขประเมินราคา: 26120037" in fx.job_context(overview(master=job))
    # an estimate no job was opened from: no "late" / "not produced" story
    mi = FakeMI({"26050258": dict(est, jobid="26050258")}, {})
    monkeypatch.setattr(fx, "session", mi)
    o = fx.job_overview("26050258")
    assert o["found"] and o["jobs_opened"] == [] and "plan" not in o
    text = fx.job_context(o)
    assert "เลข 26050258 เป็นเลขประเมินราคา" in text and "ยังไม่ได้เปิดเป็นงานผลิต" in text
    assert "แผนเครื่องจักร" not in text and "ปิดงานแล้ว" not in text


def test_ops_contexts():
    due = fx.ops_context({"kind": "due", "date_from": dt.date(2026, 11, 16), "date_to": dt.date(2026, 11, 22),
                          "keyword": None},
                         {"rows": [{"jobid": "J82602753", "job_name": "กล่อง", "custName": "ลูกค้า ก", "qty1": 5000,
                                    "due1": "2026-11-20", "printDate": "2026-11-19", "delivered": None}], "count": 251,
                          "by_day": [("2026-11-20", 120), ("2026-11-21", 131)]})
    assert "พบทั้งหมด: 251 งาน" in due and "ห้ามบอกผู้ใช้ว่าระบบแสดงหรือดึงได้แค่กี่งาน" in due
    assert "รายการด้านล่างคือ" not in due      # the cap got echoed as "แสดง 40 งานแรก" (2026-11-18)
    assert "กำหนดส่ง 2026-11-20" in due
    assert "ส่งแล้ว 0" in due and "- 2026-11-20: 120 งาน\n- 2026-11-21: 131 งาน" in due
    late = fx.ops_context({"kind": "overdue", "keyword": None},
                          {"rows": [{"jobid": "26090335", "qty1": 3300, "due1": "2026-10-19", "delivered": 0}],
                           "count": 746, "by_day": [("2026-10-19", 746)], "no_record": 600}, today=TODAY)
    assert "- ไม่มีบันทึกการส่งในระบบเลย (ไม่มีทั้งใบส่งของและพาเลทที่เบิกออก): 600 งาน" in late
    assert "- มีบันทึกการส่งแล้วแต่ยังไม่ครบ: 146 งาน" in late
    assert "ยอดส่งแล้ว = ยอดที่มากกว่าระหว่างใบส่งของกับพาเลทที่เบิกออกจากคลัง" in late
    open_ = fx.ops_context({"kind": "repairs", "status": "open"},
                           {"counts": {"wait_approve": 1, "wait_assign": 11, "assigned": 120, "other_open": 1,
                                       "done": 597, "cancelled": 94, "rejected": 3},
                            "rows": [{"ma_id": "MR1", "stage": "assigned"}]}, today=TODAY)
    assert "ใบที่แจ้งในช่วงนี้ทั้งหมด: 827 ใบ" in open_ and "- ยังไม่เสร็จ: 133 ใบ" in open_
    assert "  - รออนุมัติ: 1 ใบ\n  - อนุมัติแล้ว รอมอบหมายช่าง: 11 ใบ\n  - มอบหมายช่างแล้ว (กำลังดำเนินการ): 120 ใบ" in open_
    assert "- ซ่อมเสร็จแล้ว: 597 ใบ\n- ยกเลิก: 94 ใบ" in open_
    assert "- ไม่อนุมัติ: 3 ใบ (หัวหน้าไม่อนุมัติให้ซ่อม จึงไม่นับเป็นงานค้าง)" in open_
    assert "ผู้ใช้ถามเฉพาะใบที่ยังไม่เสร็จ: 133 ใบ" in open_
    assert "ห้ามบอกผู้ใช้ว่าระบบแสดงหรือดึงได้แค่กี่ใบ" in open_
    rep = fx.ops_context({"kind": "repairs", "date_from": None, "date_to": None, "keyword": "L444"},
                         {"counts": {"assigned": 2, "done": 5}, "rows": [{"ma_id": "MR26110178", "notify_datetime": dt.datetime(2026, 11, 17, 15, 36),
                                                            "machine_name": "L444SP", "stage": "assigned",
                                                            "problem": "ตรวจเช็คไฟฟ้าสถิต", "solution": None}]})
    assert "ใบที่แจ้งในช่วงนี้ทั้งหมด: 7 ใบ" in rep and "- ยังไม่เสร็จ: 2 ใบ" in rep and "- ซ่อมเสร็จแล้ว: 5 ใบ" in rep
    assert "สถานะ: มอบหมายช่างแล้ว (กำลังดำเนินการ)" in rep and "ไม่อนุมัติ" not in rep
    qc = fx.ops_context({"kind": "qc", "date_from": dt.date(2026, 11, 1), "date_to": TODAY, "keyword": None},
                        {"summary": {"inspections": 663, "jobs": 101, "checked": 90000, "failed": 536,
                                     "failed_inspections": 80},
                         "defects": {"major": 540, "minor": 2100},
                         "problems": [{"problem_name": "ปกยับ", "times": 78, "major": 16, "minor": 302}],
                         "jobs": [{"job_id": "J52600854", "job_name": "สมุด", "inspections": 10, "failed": 14}]})
    assert "- ตรวจ 663 ครั้ง จาก 101 งาน\n- สุ่มตรวจรวม 90,000 ชิ้น (ขนาดตัวอย่างตามตาราง AQL)" in qc
    # no lot verdict in the data: the model said "งานส่วนใหญ่ผ่านเกณฑ์ AQL" (prod 2026-11-19)
    import llm
    assert "ห้ามสรุปว่า 'ผ่านเกณฑ์' หรือ 'ไม่ผ่านเกณฑ์'" in llm.SYSTEM_PROMPT_FACTORY
    # "ไม่ผ่าน" is pieces with a MAJOR defect (= the major count on 137 of 144 inspections); minor ones aren't fails
    assert "- ชิ้นที่ไม่ผ่าน (พบข้อบกพร่องร้ายแรง major): 536 ชิ้น ใน 80 ครั้งที่ตรวจ" in qc
    assert "- ข้อบกพร่องเล็กน้อย (minor) ที่บันทึกไว้: 2,100 จุด — ไม่นับเป็นชิ้นไม่ผ่าน" in qc
    assert "ปกยับ: 78 ครั้ง" in qc and "- J52600854 (สมุด): ตรวจ 10 ครั้ง, ไม่ผ่าน 14 ชิ้น" in qc


def test_customer_context():
    p = {"kind": "customer", "keyword": "IMAGO", "show_list": True}
    rows = [{"jobid": "J82602753", "job_name": "กล่อง", "custName": "IMAGO A", "qty1": 5000, "delivered": 2000,
             "due1": "2026-11-10", "last_prod": dt.datetime(2026, 11, 9, 8, 0), "stage": "partial", "late": 1}]
    text = fx.ops_context(p, {"rows": rows, "count": 45, "late": 3, "capped": False,
                              "stages": {"not_started": 10, "producing": 20, "partial": 12, "shipped": 3},
                              "customers": [("IMAGO A", 40), ("IMAGO B", 5)]}, today=TODAY)
    assert 'งานที่ยังไม่ปิดของลูกค้า/แบรนด์ "IMAGO"' in text and "พบทั้งหมด: 45 งาน" in text
    assert "คำค้นตรงกับลูกค้าหลายราย (ต้องบอกผู้ใช้): IMAGO A 40 งาน, IMAGO B 5 งาน" in text
    # still to ship first: most open jobs are shipped and only wait to be closed (244 of 295, 2026-12-03)
    assert ("- ยังส่งไม่ครบ: 42 งาน\n  - ยังไม่มีบันทึกการผลิต: 10 งาน\n  - เริ่มผลิตแล้ว ยังไม่ได้ส่ง: 20 งาน\n"
            "  - ส่งแล้วบางส่วน: 12 งาน\n  - ในจำนวนนี้เลยกำหนดส่งแล้ว: 3 งาน\n"
            "- ส่งครบแล้ว แต่ยังไม่ได้ปิดงานในระบบ MI: 3 งาน") in text
    assert "ผลิตล่าสุด 2026-11-09 | กำหนดส่ง 2026-11-10 | สถานะ: ส่งแล้วบางส่วน (เลยกำหนด)" in text
    assert "ระบบจะแนบตารางรายการต่อท้ายคำตอบให้เอง" in text
    none = fx.ops_context(p, {"rows": [], "count": 0, "late": 0, "stages": {}, "customers": []}, today=TODAY)
    assert "ชื่อที่ถามไม่ตรงกับชื่อในระบบ" in none and "สถานะ (" not in none
    table = fx.ops_table(p, {"rows": rows * 20, "count": 45})
    assert table.startswith("**รายการ 20 จากทั้งหมด 45**\n\n| เลขงาน | ชื่องาน | ลูกค้า | สั่ง | ส่งแล้ว | ผลิตล่าสุด |")
    assert "| J82602753 | กล่อง | IMAGO A | 5,000 | 2,000 | 2026-11-09 | 2026-11-10 | ส่งแล้วบางส่วน · เลยกำหนด |" in table


@pytest.mark.parametrize("q", ["JOB ที่ ถูกเปิดเมื่อวันที่ 2 ธีวานมีกี่ job",
                               "ใช่ ค้นหาให้ไม่ได้หรอ ? วันที่ 2 ธันวาคม 2026 มีJOB ไหนบ้างที่ถูกสร้าง",
                               "วันนี้มีงานเปิดใหม่อะไรบ้าง"])
def test_opened_job_questions_reach_the_planner(q):
    # prod 2026-12-04: these went to the plain AI, which said it had no access to the job system
    assert fx.mentions_ops(q) and not fx.looks_like_job_followup(q)


def test_opened_jobs():
    rows_sql, summary, by_day, by_customer = fx.opened_queries(
        {"kind": "opened", "date_from": dt.date(2026, 12, 2), "keyword": "IMAGO"}, TODAY)
    assert "m.createDate >= '2026-12-02'" in rows_sql and "m.createDate < '2026-12-03'" in rows_sql   # one day
    assert "ISNULL(m.docType, '') <> 'est'" in rows_sql and "c.custName LIKE N'%IMAGO%'" in rows_sql   # no estimates
    assert "GROUP BY CONVERT(varchar(10), m.createDate, 120)" in by_day and "GROUP BY m.custid" in by_customer
    assert fx.effective_range({"kind": "opened"}, TODAY) == (TODAY, TODAY)
    assert fx._clean_plan({"kind": "opened"})["kind"] == "opened"
    p = {"kind": "opened", "date_from": dt.date(2026, 12, 1), "date_to": dt.date(2026, 12, 2), "keyword": None,
         "show_list": True}
    data = {"rows": [{"jobid": "J82602903", "job_name": "กล่อง", "custName": "IMAGO", "qty1": 3000, "due1": "2026-12-22",
                      "createDate": dt.datetime(2026, 12, 2, 9, 15), "cancelled": 0},
                     {"jobid": "J82602904", "job_name": "ยกเลิก กล่อง", "custName": "IMAGO", "qty1": 500,
                      "due1": "2026-12-20", "createDate": dt.datetime(2026, 12, 1, 8, 0), "cancelled": 1}],
            "count": 2, "cancelled": 1, "by_day": [("2026-12-01", 1), ("2026-12-02", 1)], "by_customer": [("IMAGO", 2)]}
    text = fx.ops_context(p, data, today=TODAY)
    assert "งานที่เปิดใหม่ในระบบ MI (ตามวันที่สร้างงาน)" in text
    assert "พบทั้งหมด: 2 งาน (ในจำนวนนี้ยกเลิกแล้ว 1 งาน)" in text and "- 2026-12-01: 1 งาน\n- 2026-12-02: 1 งาน" in text
    table = fx.ops_table(p, data)
    assert table.startswith("**รายการทั้งหมด 2**")
    assert "| J82602903 | กล่อง | IMAGO | 3,000 | 2026-12-22 | 2026-12-02 09:15 |  |" in table
    assert "| J82602904 | ยกเลิก กล่อง | IMAGO | 500 | 2026-12-20 | 2026-12-01 08:00 | ยกเลิกแล้ว |" in table
    # every customer, in a table of its own (2026-12-04: "ทำไมต้องเอามากที่สุดตลอดเลย")
    two = fx.ops_table(p, dict(data, by_customer=[("สยามยีเอส", 4), ("ฟงชัน", 2)]))
    assert two.startswith("**แยกตามลูกค้า (2 ราย)**\n\n| ลูกค้า | จำนวนงาน |\n|---|---:|\n| สยามยีเอส | 4 |\n| ฟงชัน | 2 |")
    assert "**รายการทั้งหมด 2**" in two
    assert "ห้ามเลือกเฉพาะรายที่มากที่สุด" in fx.ops_context(p, dict(data, by_customer=[("สยามยีเอส", 4), ("ฟงชัน", 2)]),
                                                         today=TODAY)
    assert "TOP 10" not in by_customer


def test_a_new_priced_job_question_is_not_an_opened_jobs_one(monkeypatch):
    # "งานใหม่ที่เคาะราคาแล้ว" is an estimate question, whatever the planner says
    monkeypatch.setattr(fx, "_plan_cached", lambda q, prev, today: (json.dumps({"kind": "opened"}), "{}"))
    assert fx.plan("งานใหม่ที่เคาะราคาแล้วเดือนนี้")[0] is None
    assert fx.plan("วันนี้มีงานเปิดใหม่อะไรบ้าง")[0]["kind"] == "opened"


def test_qc_and_repair_ranges_end_today():
    # "สัปดาห์นี้ (16–22 พ.ย.)" was shown on the 19th (prod 2026-11-19); due dates still look ahead
    week = {"date_from": dt.date(2026, 11, 16), "date_to": dt.date(2026, 11, 22)}
    assert fx.effective_range(dict(week, kind="qc"), TODAY) == (dt.date(2026, 11, 16), TODAY)
    assert fx.effective_range(dict(week, kind="repairs"), TODAY) == (dt.date(2026, 11, 16), TODAY)
    assert fx.effective_range(dict(week, kind="due"), TODAY) == (dt.date(2026, 11, 16), dt.date(2026, 11, 22))


def test_overdue_today_means_as_of_today():
    # gpt-6-luna planned "วันนี้มีงานไหนเลยกำหนดส่งบ้าง" as today..today: an empty range once
    # overdue ends yesterday, so the answer would have been 0 jobs (eval 2026-12-16)
    last_30 = (TODAY - dt.timedelta(days=30), TODAY - dt.timedelta(days=1))
    assert fx.effective_range({"kind": "overdue", "date_from": TODAY, "date_to": TODAY}, TODAY) == last_30
    assert fx.effective_range({"kind": "overdue"}, TODAY) == last_30
    # a range the user asked for in the past is kept
    nov = {"kind": "overdue", "date_from": dt.date(2026, 11, 1), "date_to": dt.date(2026, 11, 10)}
    assert fx.effective_range(nov, TODAY) == (dt.date(2026, 11, 1), dt.date(2026, 11, 10))


def test_names_in_repair_notes_are_dropped():
    assert fx.scrub_names("-สั่งซื้อ Proximity Sensor PE-B7D จำนวน 2 ตัว(ณรงค์ศักดิ์)") == \
        "สั่งซื้อ Proximity Sensor PE-B7D จำนวน 2 ตัว"
    assert "สมชาย" not in fx.scrub_names("แจ้งคุณสมชายให้เปลี่ยนลูกปืนแล้ว")
    assert fx.scrub_names("ชุดลูกกลิ้งส่งงานเข้าฉากไม่ทำงาน") == "ชุดลูกกลิ้งส่งงานเข้าฉากไม่ทำงาน"
    assert fx.scrub_names(None) == "-"
    rep = fx.ops_context({"kind": "repairs", "status": "any"}, {"counts": {"done": 1}, "rows": [
        {"ma_id": "MR1", "machine_name": "L444SP", "stage": "done",
         "problem": "กดลิฟไม่ได้", "solution": "เปลี่ยน sensor (ณรงค์ศักดิ์)"}]}, today=TODAY)
    assert "ณรงค์ศักดิ์" not in rep and "ช่วงวันที่แจ้ง: 2026-11-11 ถึง 2026-11-18" in rep


def test_cancelled_by_name_is_pointed_out():
    text = fx.job_context(overview(master=dict(MASTER, job_name="ยกเลิก - MIMS Thailand 4/2026")))
    assert "น่าจะเป็นงานที่ยกเลิกแล้ว" in text


def test_offers_and_promises_are_trimmed_from_data_answers():
    tidy = main._tidy_data_answer
    # 26110209 on prod (2026-11-18): the fact stays, the offer/promise goes
    got = tidy("งาน 26110209 ตอนนี้ยังไม่เริ่มผลิต และยังไม่ปิดงานครับ/ค่ะ\n\nหมายเหตุเพิ่มเติม\n"
               "- ในชื่องานมีคำว่า “ยกเลิก” ระบบระบุว่าอาจเป็นงานที่ยกเลิกแล้ว แม้ยังไม่ได้ติ๊กยกเลิกในระบบ "
               "หากต้องการให้ยืนยันสถานะการยกเลิกอย่างเป็นทางการ แจ้งได้ครับ/ค่ะ จะตรวจเช็คให้ต่อเนื่อง")
    assert got.startswith("งาน 26110209 ตอนนี้ยังไม่เริ่มผลิต และยังไม่ปิดงานค่ะ")
    assert "อาจเป็นงานที่ยกเลิกแล้ว แม้ยังไม่ได้ติ๊กยกเลิกในระบบ" in got
    assert "หากต้องการ" not in got and "ตรวจเช็คให้" not in got and "ครับ/ค่ะ" not in got
    # a whole offer line goes; a heading left empty goes with it
    got = tidy("มีใบแจ้งซ่อมค้าง 140 ใบ\n- MR1 ...\n\nหมายเหตุ\n"
               "- หากต้องการรายชื่อครบทุกเครื่อง แจ้งได้เลยครับ จะสรุปให้เป็นชุดถัดไป")
    assert got == "มีใบแจ้งซ่อมค้าง 140 ใบ\n- MR1 ..."
    plain = "สัปดาห์นี้มีงานต้องส่ง 229 งาน\n\n| เลขงาน | ชื่องาน |\n|---|---|\n| J82602753 | กล่อง |"
    assert tidy(plain) == plain                              # a well-formed table is left alone
    # prod 2026-11-18: an offer phrased with verbs the first list didn't have
    got = tidy("เดือนนี้ยังไม่มีงานเคาะราคาเลยค่ะ\n- ระบบระบุว่าพบทั้งหมด 0 งาน\n"
               "หากต้องการดูย้อนหลังมากกว่านี้หรือเปลี่ยนช่วงวันที่ สามารถระบุช่วงใหม่เพื่อให้ดึงข้อมูลเพิ่มเติมได้ค่ะ")
    assert got == "เดือนนี้ยังไม่มีงานเคาะราคาเลยค่ะ\n- ระบบระบุว่าพบทั้งหมด 0 งาน"


def test_a_record_copied_as_one_piped_bullet_is_split():
    # the estimate answer on prod, 2026-11-18
    got = main._tidy_data_answer(
        "มีงานเคาะราคาแล้วเดือนนี้ 1 งาน รวมมูลค่า 31,947.09 บาท (ราคาก่อน VAT)\n\n"
        "รายละเอียดจากระบบประเมินราคา:\n"
        "- E26110001 | กล่อง AROMA OIL แบบปลอกสวม | ลูกค้า: ศิริ แลบอราทอรีส์ | จำนวนที่ขอราคา: 2,000 ชิ้น | "
        "ราคา: 31,947.09 บาท (ก่อน VAT ที่จำนวน 2,000 ชิ้น) | อนุมัติ: 2026-11-06 14:52\n\n"
        "ข้อมูลอ้างอิงจากระบบประเมินราคา ช่วงวันที่ 2026-11-01 ถึง 2026-11-18 โดยแสดงเฉพาะรายการล่าสุดตามเงื่อนไขดังกล่าว")
    assert got.endswith(
        "- **E26110001 กล่อง AROMA OIL แบบปลอกสวม**\n"
        "  - ลูกค้า: ศิริ แลบอราทอรีส์\n"
        "  - จำนวนที่ขอราคา: 2,000 ชิ้น\n"
        "  - ราคา: 31,947.09 บาท (ก่อน VAT ที่จำนวน 2,000 ชิ้น)\n"
        "  - อนุมัติ: 2026-11-06 14:52")
    assert "ข้อมูลอ้างอิงจาก" not in got and " | " not in got
    table = "สัปดาห์นี้ 2 งาน\n\n| เลขที่ | ชื่องาน | จำนวน |\n|---|---|---|\n| E1 | กล่อง | 100 |\n| E2 | ซอง | 50 |"
    assert main._tidy_data_answer(table) == table              # real tables stay as they are
    assert main._tidy_data_answer("- ส่งแล้ว 2,350 | เหลือ 0") == "- ส่งแล้ว 2,350 | เหลือ 0"   # one bar: left alone


def test_notes_meant_for_the_model_are_not_shown():
    # prod 2026-11-18: "(ระบบจะแนบตารางรายละเอียดรายการต่อท้ายคำตอบให้เอง)" sat above the table
    tidy = main._tidy_data_answer
    got = tidy("พบงานที่เลยกำหนดส่ง 746 งาน โดยในจำนวนนี้ 681 งานไม่มีบันทึกการส่งค่ะ\n\n"
               "(ระบบจะแนบตารางรายละเอียดรายการต่อท้ายคำตอบให้เอง)")
    assert got == "พบงานที่เลยกำหนดส่ง 746 งาน โดยในจำนวนนี้ 681 งานไม่มีบันทึกการส่งค่ะ"
    assert tidy("พบ 746 งาน (ระบบจะแนบตารางให้เอง) ค่ะ") == "พบ 746 งาน ค่ะ"
    assert tidy("พบ 746 งานค่ะ\nระบบจะแนบตารางรายการให้ด้านล่างค่ะ") == "พบ 746 งานค่ะ"
    assert tidy("ข้อมูลประกอบด้านล่างมี 40 งาน\nพบ 3 งานค่ะ") == "พบ 3 งานค่ะ"
    # reworded without the parenthesis, after the first fix (prod 2026-11-18)
    assert tidy("พบ 745 งานค่ะ\nตารางรายละเอียดรายงานฉบับเต็ม ระบบจะแนบต่อท้ายให้อัตโนมัติค่ะ") == "พบ 745 งานค่ะ"
    assert tidy("พบ 745 งานค่ะ\nดูรายละเอียดในตารางด้านล่างได้เลยค่ะ") == \
        "พบ 745 งานค่ะ\nดูรายละเอียดในตารางด้านล่างได้เลยค่ะ"          # pointing at the table is fine


def test_a_long_overdue_range_is_summed_by_week():
    # a 29-day list written on one line came back as one long "· a · b · c" bullet (prod 2026-11-18)
    days = [((dt.date(2026, 10, 19) + dt.timedelta(days=i)).isoformat(), 10) for i in range(30)]
    text = fx.ops_context({"kind": "overdue", "keyword": None},
                          {"rows": [], "count": 300, "by_day": days, "no_record": 0}, today=TODAY)
    assert "จำนวนงานแยกตามสัปดาห์ของวันกำหนดส่ง" in text
    assert "- 2026-10-19 ถึง 2026-10-25: 70 งาน" in text and "- 2026-11-16 ถึง 2026-11-17: 20 งาน" in text
    assert "2026-10-20: 10 งาน" not in text


def test_a_list_written_on_one_line_becomes_sub_bullets():
    tidy = main._tidy_data_answer
    got = tidy("พบ 745 งานค่ะ\n- สรุปตามวันกำหนดส่ง: · 2026-10-19 = 12 งาน · 2026-10-20 = 26 งาน · 2026-10-21 = 20 งาน")
    assert got == ("พบ 745 งานค่ะ\n- สรุปตามวันกำหนดส่ง:\n  - 2026-10-19 = 12 งาน\n  - 2026-10-20 = 26 งาน\n"
                   "  - 2026-10-21 = 20 งาน")
    assert tidy("- อนุมัติ 2026-11-18 11:25 · ราคา 100 · ลูกค้า ก") == "- อนุมัติ 2026-11-18 11:25 · ราคา 100 · ลูกค้า ก"
    assert tidy("เฉลี่ยวันละ 36.7 งาน · ลูกค้า 214 ราย · นับทุกใบ") == "เฉลี่ยวันละ 36.7 งาน · ลูกค้า 214 ราย · นับทุกใบ"


def test_ops_tables_are_built_in_code():
    due = fx.ops_table({"kind": "due"}, {"count": 229, "rows": [
        {"jobid": "J82602753", "job_name": "กล่อง | A", "custName": "ลูกค้า ก", "qty1": 5000, "delivered": None,
         "printDate": "2026-11-19", "due1": "2026-11-20"}]})
    assert due.startswith("**รายการ 1 จากทั้งหมด 229**\n\n| เลขงาน | ชื่องาน | ลูกค้า | สั่ง | ส่งแล้ว |")
    assert "|---|---|---|---:|---:|---|---|" in due
    assert "| J82602753 | กล่อง / A | ลูกค้า ก | 5,000 | 0 | 2026-11-19 | 2026-11-20 |" in due
    rep = fx.ops_table({"kind": "repairs"}, {"counts": {"wait_assign": 1}, "rows": [
        {"ma_id": "MR26110135", "machine_name": "L444SP", "problem": "กดลิฟไม่ได้ (ณรงค์ศักดิ์)", "stage": "wait_assign",
         "notify_datetime": dt.datetime(2026, 11, 13, 11, 7)}]})
    assert "| MR26110135 | L444SP | กดลิฟไม่ได้ | อนุมัติแล้ว รอมอบหมายช่าง | 2026-11-13 11:07 |" in rep
    # the title counts what was asked: "จากทั้งหมด 827" sat over 133 open tickets
    many = [{"ma_id": f"MR{i}", "stage": "assigned"} for i in range(40)]
    title = fx.ops_table({"kind": "repairs", "status": "open"},
                         {"counts": {"assigned": 133, "done": 597, "cancelled": 94}, "rows": many})
    assert title.startswith("**รายการ 40 จากทั้งหมด 133**") and title.count("| MR") == 40   # every row fetched
    assert "ณรงค์ศักดิ์" not in rep and "จากทั้งหมด" not in rep
    assert fx.ops_table({"kind": "qc"}, {"rows": [{"x": 1}]}) == ""
    # a check on the last answer ("มีเยอะขนาดนั้นเลยหรอ") gets no table again
    assert fx.ops_table({"kind": "due", "show_list": False}, {"count": 229, "rows": [{"jobid": "J1"}]}) == ""
    assert fx.ops_table({"kind": "due"}, {"count": 0, "rows": []}) == ""


@pytest.mark.parametrize("question, table", [
    ("เดือนนี้มีงานเคาะราคาแล้วกี่งาน", True),
    ("ของเดือนตุลาคมหล่ะ", True),
    ("แล้วเดือนที่แล้วล่ะ", True),
    ("มีของลูกค้า AROMA ไหม", True),
    ("มีงานต้องส่งพรุ่งนี้หรือเปล่า", True),
    ("ทำไมตาราง excel ไม่ออกมาด้วยครับ", True),
    ("ขอเป็นตาราง excel", True),
    ("ขอดูรายการทั้งหมด", True),
    ("ของเดือนนี้มี 661 ใบเลยหรอ", False),
    ("มี 661 ใบเลยหรอครับ", False),
    ("จริงเหรอ", False),
    ("ตัวเลขนี้ถูกต้องไหม", False),
    ("งานค้างซ่อมมีเยอะขนาดนั้นเลยหรอ", False),
    ("อันไหนแพงสุด", False),
    ("ลูกค้าไหนมีงานมากที่สุด", False),
    ("เครื่องไหนค้างซ่อมนานสุด", False),
])
def test_the_table_rule(question, table):
    assert fx.wants_list(question) is table


def test_plan_sets_show_list_from_the_question(monkeypatch):
    raw = json.dumps({"kind": "due", "show_list": False})
    monkeypatch.setattr(fx, "_plan_cached", lambda q, prev, today: (raw, "{}"))
    assert fx.plan("สัปดาห์หน้าล่ะ")[0]["show_list"] is True
    assert fx.plan("มีเยอะขนาดนั้นเลยหรอ")[0]["show_list"] is False
    assert fx.plan("ขอดูใบแจ้งซ่อมที่ค้างทั้งหมด")[0]["full_list"] is True


@pytest.mark.parametrize("question, everything", [
    ("ถ้าให้แสดงมาทั้ง 661 งานเลยได้มั้ยครับ", True),
    ("ขอดูรายการทั้งหมด", True),
    ("ขอเป็นตาราง excel", True),
    ("อยากได้ทั้งหมดเลย", True),
    ("แสดงทุกงานของเดือนนี้", True),
    ("ขอดูใบแจ้งซ่อมที่ค้างทั้งหมด", True),
    ("เดือนนี้มีงานเคาะราคาทั้งหมดกี่งาน", False),    # a count, not a list
    ("งานค้างซ่อมทั้งหมดมีกี่ใบ", False),
    ("ของเดือนตุลาคมหล่ะ", False),
])
def test_the_everything_rule(question, everything):
    assert fx.wants_all(question) is everything


def test_a_full_list_fetches_and_shows_every_row():
    p = {"kind": "due", "date_from": dt.date(2026, 11, 16), "date_to": dt.date(2026, 11, 22), "keyword": None,
         "status": "any", "full_list": True}
    assert fx.due_queries(p, dt.date(2026, 11, 18))[0].startswith("SELECT TOP 1000 ")
    assert fx.repair_queries(dict(p, kind="repairs"), dt.date(2026, 11, 18))[0].startswith("SELECT TOP 1000 ")
    # every row without "ทั้งหมด" too (owner, 2026-12-03); the model still sees MAX_ROWS
    assert fx.due_queries(dict(p, full_list=False), dt.date(2026, 11, 18))[0].startswith("SELECT TOP 1000 ")
    assert fx.repair_queries(dict(p, kind="repairs", full_list=False), dt.date(2026, 11, 18))[0].startswith(
        "SELECT TOP 1000 ")
    rows = [{"jobid": f"J{i}", "job_name": "x", "qty1": 1, "due1": "2026-11-19"} for i in range(229)]
    table = fx.ops_table(p, {"count": 229, "rows": rows})
    assert table.startswith("**รายการทั้งหมด 229**") and table.count("| J") == 229
    text = fx.ops_context(p, {"count": 229, "rows": rows, "by_day": []}, dt.date(2026, 11, 18))
    assert "ผู้ใช้ขอดูรายการทั้งหมด" in text and text.count("- J") == fx.MAX_ROWS   # the model sees MAX_ROWS


def test_tables_show_every_row_unless_a_number_is_asked():
    rows = [{"jobid": f"J{i}", "job_name": "x", "qty1": 1, "due1": "2026-11-19"} for i in range(60)]
    every = fx.ops_table({"kind": "due"}, {"count": 60, "rows": rows})
    assert every.startswith("**รายการทั้งหมด 60**") and every.count("| J") == 60
    five = fx.ops_table({"kind": "due", "limit": 5}, {"count": 60, "rows": rows})
    assert five.startswith("**รายการ 5 จากทั้งหมด 60**") and five.count("| J") == 5


@pytest.mark.parametrize("q, n", [
    ("ขอ 10 งานล่าสุด", 10), ("แค่ 5 รายการ", 5), ("top 20", 20), ("10 งานแรก", 10), ("ขอดู 3 ใบ", 3),
    ("ขอดูรายการทั้งหมด", None), ("เดือนนี้มีงานเคาะราคาแล้วกี่งาน", None), ("งาน 26110209 ถึงไหน", None),
    ("ภายใน 7 วันมีงานต้องส่งไหม", None),
])
def test_the_number_rule(q, n):
    assert fx.wants_top(q) == n


def test_a_model_table_without_its_separator_is_repaired():
    got = main._tidy_data_answer("สรุป 2 งานค่ะ\nตาราง:\n| เลขที่ | ราคา |\n| E1 | 100 |\n| E2 | 200 |")
    assert got == "สรุป 2 งานค่ะ\nตาราง:\n\n| เลขที่ | ราคา |\n|---|---|\n| E1 | 100 |\n| E2 | 200 |"


def test_off_switch(monkeypatch):
    import mi_auth

    monkeypatch.setattr(mi_auth, "mi_enabled", lambda: True)
    monkeypatch.setattr(fx, "FACTORY_MODE", "off")
    assert not fx.enabled()
    monkeypatch.setattr(fx, "FACTORY_MODE", "on")
    assert fx.enabled()


# ── priced jobs: nothing in range → the newest ones instead ─────────────────

def test_priced_jobs_empty_range_gives_the_latest(monkeypatch):
    calls = []

    def fake_query(sql, params=()):
        calls.append(sql)
        if sql.startswith("SELECT COUNT(*)"):        # the totals queries (rows count price tiers inside)
            return [{"n": 0, "total": None, "priced": 0}]
        if "l.estimate_date >=" in sql or "FROM MI2_ESTIMATE.dbo.tb_rfq r " in sql:
            return []
        return [{"job_id": "E26110464", "job_name": "Rep.SRP (Tray)", "status_id": 3, "source_system": "V1",
                 "price_qty": 3000, "price_ex": 26305.78, "total_price": 27094.95, "currency_no": "THB", "tiers": 1}]

    monkeypatch.setattr(pj, "_run_both", lambda a, b: ([fake_query(s) for s in a], [fake_query(s) for s in b]))
    p = {"status": "approve", "date_from": dt.date(2026, 11, 16), "date_to": dt.date(2026, 11, 18), "keyword": None}
    data = pj.search(p)
    assert data["count"] == 0 and data["latest"][0]["job_id"] == "E26110464"
    latest = [c for c in calls if c.startswith("SELECT TOP 3 ")]
    assert len(latest) == 2 and not any("l.estimate_date >=" in c or "r.approved_at >=" in c for c in latest)
    text = pj.to_context(p, data)
    assert "พบทั้งหมด: 0 งาน" in text and "งานล่าสุดที่ตรงสถานะ" in text and "E26110464" in text


# ── in the chat pipeline ────────────────────────────────────────────────────

@pytest.fixture
def live(pipe, monkeypatch):  # noqa: F811
    monkeypatch.setattr(main, "_is_factory_query", REAL_IS)
    monkeypatch.setattr(main, "_try_factory_answer", REAL_TRY)
    monkeypatch.setattr(fx, "enabled", lambda: True)
    monkeypatch.setattr(linsip, "LINSIP_ENABLED", False)
    pipe.jobs, pipe.plans, pipe.docs = [], [], []
    monkeypatch.setattr(fx, "job_overview", lambda job: pipe.jobs.append(job) or overview(job=job))
    monkeypatch.setattr(fx, "plan", lambda q, previous="": pipe.plans.append((q, previous)) or (
        {"kind": "due", "date_from": dt.date(2026, 11, 16), "date_to": dt.date(2026, 11, 22), "keyword": None,
         "status": "any"}, {"model": "gpt-4o-mini", "prompt_tokens": 300, "completion_tokens": 30, "cost_usd": 0.0001}))
    monkeypatch.setattr(fx, "run_plan", lambda p: {"rows": [], "count": 0})

    def answer(question, images, docs, history=None, system_prompt=None):
        pipe.docs.append((docs, system_prompt))
        return "งานนี้ส่งไปแล้ว 2,350 ชิ้น", {"model": "gpt-4.1", "prompt_tokens": 2000, "completion_tokens": 150,
                                             "cost_usd": 0.005}

    monkeypatch.setattr(main, "answer_with_files", answer)
    return pipe


def test_job_question_is_answered_from_mi(live):
    events = stream("J52600854 ถึงไหนแล้ว ส่งไปกี่ชิ้น")
    assert events[-1]["source"] == "factory_job"
    assert live.jobs == ["J52600854"] and live.safety == [] and live.plans == []   # no classifier, no planner
    docs, prompt = live.docs[0]
    assert docs[0][0] == "ระบบงาน MI" and "J52600854" in docs[0][1] and "ระบบงาน MI" in prompt
    assert live.saved[-1]["source"] == "factory_job"


def test_wi_page_is_added_for_j_jobs_when_linsip_is_on(live, monkeypatch):
    monkeypatch.setattr(linsip, "LINSIP_ENABLED", True)
    monkeypatch.setattr(linsip, "fetch_job_wi", lambda job: ("ใบสั่งงาน WI " + job, "กาว: PVA"))
    stream("J52600854 ใช้กาวอะไร ส่งยัง")
    docs, _ = live.docs[-1]
    assert [d[0] for d in docs] == ["ระบบงาน MI", "ใบสั่งงาน WI J52600854"]


def test_job_follow_up_reuses_the_number(live):
    live.history = [{"role": "user", "content": "งาน 26110209 ถึงไหนแล้ว"}, {"role": "assistant", "content": "…"}]
    events = stream("แล้วส่งของไปหรือยัง")
    assert events[-1]["source"] == "factory_job" and live.jobs == ["26110209"]


def test_a_question_about_many_jobs_is_not_a_follow_up(live):
    # prod 2026-11-18: right after "J82601825 ส่งของไปกี่ชิ้นแล้ว" this was answered about J82601825 only
    live.history = [{"role": "user", "content": "J82601825 ส่งของไปกี่ชิ้นแล้ว"}, {"role": "assistant", "content": "…"}]
    events = stream("งานที่เลยกำหนดส่งมีกี่งาน")
    assert events[-1]["source"] == "factory" and live.jobs == []


@pytest.mark.parametrize("q, follow", [
    ("แล้วส่งของไปหรือยัง", True),
    ("ส่งไปกี่ชิ้นแล้ว", True),
    ("งานนี้เลยกำหนดส่งหรือยัง", True),
    ("ใช้เครื่องไหนผลิต", True),
    ("งานที่เลยกำหนดส่งมีกี่งาน", False),
    ("มีงานที่ต้องส่งพรุ่งนี้กี่งาน", False),
    ("สัปดาห์นี้งานไหนต้องส่งบ้าง", False),
    ("งานของลูกค้า IMAGO ถึงไหนบ้าง", False),
    ("ลูกค้าโชติวัฒน์มีงานค้างอะไรบ้าง", False),
])
def test_follow_up_rule(q, follow):
    assert fx.looks_like_job_followup(q) is follow


def test_due_question_goes_through_the_planner(live):
    events = stream("สัปดาห์นี้มีงานต้องส่งกี่งาน")
    # asked by the classifier gate and by the answer step — one AI call in real life (_plan_cached)
    assert events[-1]["source"] == "factory" and set(live.plans) == {("สัปดาห์นี้มีงานต้องส่งกี่งาน", "")}
    assert "พบทั้งหมด: 0 งาน" in live.docs[0][0][0][1]
    assert live.saved[-1]["usage"]["cost_usd"] == pytest.approx(0.0051)


def test_customer_question_right_after_a_job_is_not_about_that_job(live, monkeypatch):
    live.history = [{"role": "user", "content": "J82601825 ส่งของไปกี่ชิ้นแล้ว"}, {"role": "assistant", "content": "…"}]
    monkeypatch.setattr(fx, "plan", lambda q, previous="": live.plans.append((q, previous)) or (
        {"kind": "customer", "keyword": "IMAGO", "show_list": True, "full_list": False}, {}))
    monkeypatch.setattr(fx, "run_plan", lambda p: {"rows": [], "count": 0, "stages": {}, "late": 0, "customers": []})
    events = stream("งานของลูกค้า IMAGO ถึงไหนบ้าง")
    assert events[-1]["source"] == "factory" and live.jobs == []
    assert 'งานที่ยังไม่ปิดของลูกค้า/แบรนด์ "IMAGO"' in live.docs[0][0][0][1]


def test_a_lookup_answer_streams_like_the_others(live, monkeypatch):
    # prod 2026-12-03: the whole answer came as one delta — a flash, then a lump with a 260-row table
    monkeypatch.setattr(main, "answer_with_files", lambda *a, **k: (
        "วันนี้มีแผนผลิต 263 แผนงาน ผลิตได้ 17.76% ของแผนค่ะ", {"model": "gpt-4.1", "cost_usd": 0.001}))
    monkeypatch.setattr(fx, "ops_table", lambda p, d: "**รายการทั้งหมด 1**\n\n| a | b |\n|---|---|\n| 1 | 2 |")
    events = stream("สัปดาห์นี้มีงานต้องส่งกี่งาน")
    assert {"type": "status", "state": "mi_lookup"} in events           # "กำลังดึงข้อมูลจากระบบ MI…"
    deltas = [e["v"] for e in events if e["type"] == "delta"]
    assert len(deltas) > 2 and deltas[-1].startswith("\n\n**รายการทั้งหมด 1**")   # the table comes whole, last
    shown = "".join(deltas)
    assert shown.startswith("วันนี้มีแผนผลิต 263 แผนงาน ผลิตได้ 17.76% ของแผนค่ะ\n\n"
                            "**รายการทั้งหมด 1**\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n---\n**ที่มาของข้อมูล** · ดึงเมื่อ ")
    # where the data came from, under every data answer (2026-12-04); the tables for admins only
    assert "- ระบบงาน MI — งานที่ถึงกำหนดส่งลูกค้า ตามวันกำหนดส่ง 2026-11-16 ถึง 2026-11-22" in shown
    assert "ตาราง/แหล่งข้อมูล (เห็นเฉพาะ admin)" in shown and live.saved[-1]["answer"] == shown


def test_source_notes():
    job = fx.source_note("job", "26120037", {"found": True, "master": dict(MASTER, jobid="J82602903"),
                                             "from_est": {"est": "26120037", "jobs": ["J82602903"]}})
    assert "- ระบบงาน MI — งาน J82602903 (เปิดจากเลขประเมินราคา 26120037)" in job
    assert "[JOB SUMMARY J82602903](http://192.168.5.32:8081/planning/totalqty/summary_jobstatus.php?jobid=J82602903)" in job
    assert "[ใบสั่งงาน WI J82602903](http://192.168.5.40/planning/mi/mi_wi.php?jobid=J82602903)" in job
    assert "เห็นเฉพาะ admin" not in job                          # tables for admins only
    assert "mi.dbo.mi" in fx.source_note("job", "J1", {"found": False}, admin=True)
    opened = fx.source_note("ops", {"kind": "opened", "date_from": dt.date(2026, 12, 2)}, {}, today=TODAY)
    assert "งานตามวันที่สร้างงาน 2026-12-02" in opened and "ไม่รวมเลขประเมินราคา" in opened
    prod = fx.source_note("ops", {"kind": "production"}, {"days": [{"date": "2026-12-03"}], "shift": "night"})
    assert "Production Dashboard — วันที่ 2026-12-03 · กะกลางคืน" in prod and "dashboard/index.php" in prod
    import llm
    assert "ไม่ต้องเขียนส่วน 'ที่มาของข้อมูล'" in llm.SYSTEM_PROMPT_FACTORY


def test_not_a_lookup_goes_the_normal_way(live, monkeypatch):
    monkeypatch.setattr(fx, "plan", lambda q, previous="": (None, {}))
    events = stream("วิธีซ่อมเครื่องพิมพ์เบื้องต้นทำยังไง")
    assert events[-1]["source"] not in {"factory", "factory_job"}
    assert live.safety == ["วิธีซ่อมเครื่องพิมพ์เบื้องต้นทำยังไง"]


def test_mi_down_gives_a_thai_message(live, monkeypatch):
    def boom(job):
        raise ConnectionError("linked server timeout")

    monkeypatch.setattr(fx, "job_overview", boom)
    events = stream("J52600854 ถึงไหนแล้ว")
    assert events[-1]["source"] == "factory_error"
    assert "ดึงข้อมูลจากระบบงาน MI ไม่สำเร็จ" in "".join(e.get("v", "") for e in events if e["type"] == "delta")
    assert "factory_failed" in live.audits and live.docs == []


def test_switched_off_leaves_linsip_in_charge(live, monkeypatch):
    monkeypatch.setattr(fx, "enabled", lambda: False)
    assert main._try_factory_answer({"id": 1}, "J52600854 ถึงไหนแล้ว", 5, "normal", None) is None


def test_non_stream_chat_too(live):
    r = post("J52600854 ถึงไหนแล้ว").json()
    assert r["source"] == "factory_job" and "2,350" in r["answer"]

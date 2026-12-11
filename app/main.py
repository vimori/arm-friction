# -*- coding: utf-8 -*-
"""АРМ специалиста по контролю фрикционных характеристик рулёжных дорожек.

Веб-приложение на FastAPI, доступ к PostgreSQL через psycopg.
Запуск:  uvicorn main:app --port 8000
"""

import io
import os
from datetime import date, datetime
from urllib.parse import urlencode

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import (HTMLResponse, RedirectResponse, Response,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from openpyxl import Workbook
from psycopg.rows import dict_row

BASE = os.path.dirname(os.path.abspath(__file__))
DSN = os.environ.get(
    "ARM_DSN",
    "host=localhost port=55432 dbname=arm_friction user=postgres")

app = FastAPI(title="АРМ контроля сцепления")
app.mount("/static", StaticFiles(directory=os.path.join(BASE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(BASE, "templates"))

STATUS_CLASS = {
    "норма": "ok", "планирование работ": "warn", "недопустимо": "bad",
    "открыто": "bad", "в работе": "warn", "устранено": "ok", "отменено": "mute",
    "назначено": "warn", "выполнено": "ok", "подтверждено": "ok",
    "черновик": "warn", "завершено": "ok", "утверждено": "ok",
}
templates.env.filters["catclass"] = lambda v: STATUS_CLASS.get(v, "mute")
templates.env.filters["statusclass"] = lambda v: STATUS_CLASS.get(v, "mute")


def db():
    return psycopg.connect(DSN, row_factory=dict_row,
                           options="-c timezone=Europe/Minsk")


def redirect(url, msg=None, err=None, note=None):
    params = {k: v for k, v in (("msg", msg), ("err", err), ("note", note)) if v}
    if params:
        url += ("&" if "?" in url else "?") + urlencode(params)
    return RedirectResponse(url, status_code=303)


def err_text(exc):
    text = str(exc).strip().splitlines()[0]
    for prefix in ("ERROR:  ", "ERROR: "):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text


def page(request, name, http=200, **ctx):
    ctx.setdefault("title", "АРМ контроля сцепления")
    ctx["msg"] = request.query_params.get("msg")
    ctx["err"] = request.query_params.get("err")
    ctx["note"] = request.query_params.get("note")
    return templates.TemplateResponse(request, name, ctx, status_code=http)


@app.exception_handler(psycopg.OperationalError)
async def db_unavailable(request: Request, exc):
    return page(request, "error.html", http=503,
                title="Нет связи с базой данных",
                message="Сервер базы данных недоступен. Проверьте, что служба PostgreSQL "
                        "запущена и параметры соединения в переменной ARM_DSN верны.")


@app.exception_handler(psycopg.Error)
async def db_error(request: Request, exc):
    return page(request, "error.html", http=500,
                title="Ошибка базы данных", message=err_text(exc))


# --------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    with db() as conn:
        counters = conn.execute("""
            SELECT (SELECT count(*) FROM element) AS elements,
                   (SELECT count(*) FROM section) AS sections,
                   (SELECT count(*) FROM defect
                     WHERE status IN ('открыто', 'в работе')) AS open_defects,
                   (SELECT count(*) FROM work_order
                     WHERE status = 'назначено') AS orders
        """).fetchone()

        problems = conn.execute("""
            SELECT * FROM v_section_state
             WHERE category = 'недопустимо'
             ORDER BY checked_on DESC
             LIMIT 5
        """).fetchall()

        inspections = conn.execute("""
            SELECT i.id,
                   to_char(i.conducted_at, 'DD.MM.YYYY') AS conducted_on,
                   e.code AS element_code,
                   p.full_name AS employee,
                   i.status
              FROM inspection i
              JOIN element e ON e.id = i.element_id
              JOIN employee p ON p.id = i.employee_id
             ORDER BY i.conducted_at DESC
             LIMIT 6
        """).fetchall()

    return page(request, "index.html", title="Обзор",
                today=date.today().strftime("%d.%m.%Y"),
                counters=counters, problem_sections=problems,
                inspections=inspections)


@app.get("/elements", response_class=HTMLResponse)
def elements(request: Request, kind: str = "", q: str = ""):
    with db() as conn:
        rows = conn.execute("""
            SELECT e.id, e.code, e.kind, e.name, e.surface, e.length_m,
                   count(s.id) AS sections,
                   (SELECT max(i.conducted_at)::date
                      FROM inspection i
                     WHERE i.element_id = e.id AND i.status <> 'черновик') AS last_check
              FROM element e
              LEFT JOIN section s ON s.element_id = e.id
             WHERE (%(kind)s::varchar IS NULL OR e.kind = %(kind)s::varchar)
               AND (%(q)s::varchar IS NULL OR e.code ILIKE %(q)s::varchar
                    OR e.name ILIKE %(q)s::varchar)
             GROUP BY e.id
             ORDER BY e.code
        """, {"kind": kind or None, "q": "%" + q + "%" if q else None}).fetchall()
    return page(request, "elements.html", title="Элементы", elements=rows,
                kind=kind, q=q)


@app.get("/elements/{element_id}", response_class=HTMLResponse)
def element_card(request: Request, element_id: int):
    with db() as conn:
        element = conn.execute(
            "SELECT * FROM element WHERE id = %s", (element_id,)).fetchone()
        if not element:
            return page(request, "error.html", http=404, title="Элемент не найден",
                        message="Элемент аэродрома с указанным номером не зарегистрирован.")

        sections = conn.execute("""
            SELECT s.id, s.number, s.start_m, s.end_m,
                   v.checked_on, v.friction, v.category
              FROM section s
              LEFT JOIN v_section_state v ON v.section_id = s.id
             WHERE s.element_id = %s
             ORDER BY s.number
        """, (element_id,)).fetchall()

        inspections = conn.execute("""
            SELECT i.id, to_char(i.conducted_at, 'DD.MM.YYYY') AS conducted_on,
                   d.model AS device, p.full_name AS employee, i.status
              FROM inspection i
              JOIN device d ON d.id = i.device_id
              JOIN employee p ON p.id = i.employee_id
             WHERE i.element_id = %s
             ORDER BY i.conducted_at DESC
        """, (element_id,)).fetchall()

        defects = conn.execute("""
            SELECT v.section_no, v.checked_on AS detected_on, v.friction, v.defect_status
              FROM v_open_defects v
             WHERE v.element_code = %s
             ORDER BY v.detected_on
        """, (element["code"],)).fetchall()

    last = sections[-1] if sections else None
    return page(request, "element.html", title=element["code"],
                element=element, sections=sections, inspections=inspections,
                defects=defects,
                next_number=(last["number"] + 1) if last else 1,
                next_start=last["end_m"] if last else 0)


@app.post("/elements/{element_id}/sections")
async def add_section(request: Request, element_id: int):
    form = await request.form()
    url = "/elements/%d" % element_id
    try:
        with db() as conn:
            conn.execute("""
                INSERT INTO section (element_id, number, start_m, end_m)
                VALUES (%s, %s, %s, %s)
            """, (element_id, int(form["number"]), int(form["start_m"]),
                  int(form["end_m"])))
        return redirect(url, msg="Участок добавлен.")
    except (ValueError, psycopg.Error) as exc:
        return redirect(url, err=err_text(exc) if not isinstance(exc, ValueError)
                        else "Проверьте числовые значения полей.")


@app.get("/inspections", response_class=HTMLResponse)
def inspections(request: Request, status: str = "", element: str = ""):
    with db() as conn:
        rows = conn.execute("""
            SELECT i.id,
                   to_char(i.conducted_at, 'DD.MM.YYYY HH24:MI') AS conducted_at,
                   e.code AS element_code,
                   d.model AS device,
                   p.full_name AS employee,
                   i.status,
                   (SELECT count(*) FROM measurement m
                     WHERE m.inspection_id = i.id) AS measurements
              FROM inspection i
              JOIN element e ON e.id = i.element_id
              JOIN device d ON d.id = i.device_id
              JOIN employee p ON p.id = i.employee_id
             WHERE (%(status)s::varchar IS NULL OR i.status = %(status)s::varchar)
               AND (%(element)s::varchar IS NULL OR e.code ILIKE %(element)s::varchar)
             ORDER BY i.conducted_at DESC
        """, {"status": status or None,
              "element": "%" + element + "%" if element else None}).fetchall()
    return page(request, "inspections.html", title="Обследования",
                inspections=rows, status=status, element=element)


@app.get("/inspections/new", response_class=HTMLResponse)
def inspection_new(request: Request, element_id: int = 0):
    with db() as conn:
        elements = conn.execute(
            "SELECT id, code, name, kind FROM element ORDER BY code").fetchall()
        devices = conn.execute("""
            SELECT d.id, d.kind, d.model, d.serial_no,
                   max(v.valid_until) AS valid_until
              FROM device d
              JOIN verification v ON v.device_id = d.id
             WHERE current_date BETWEEN v.verified_on AND v.valid_until
             GROUP BY d.id
             ORDER BY d.kind, d.model
        """).fetchall()
        employees = conn.execute(
            "SELECT id, full_name, position FROM employee ORDER BY full_name").fetchall()
    return page(request, "inspection_new.html", title="Новое обследование",
                elements=elements, devices=devices, employees=employees,
                selected_element=element_id,
                default_dt=datetime.now().strftime("%Y-%m-%dT%H:%M"))


@app.post("/inspections")
async def inspection_create(request: Request):
    form = await request.form()
    missing = [f for f in ("element_id", "device_id", "employee_id",
                           "conducted_at", "surface_state")
               if not (form.get(f) or "").strip()]
    if missing:
        return page(request, "error.html", http=422,
                    title="Заполнены не все обязательные поля",
                    message="Не указаны обязательные поля формы: %s. "
                            "Обследование не создано." % ", ".join(missing))
    try:
        element_id = int(form["element_id"])
        device_id = int(form["device_id"])
        employee_id = int(form["employee_id"])
    except ValueError:
        return page(request, "error.html", http=422,
                    title="Некорректное значение",
                    message="Идентификаторы элемента, прибора и исполнителя "
                            "должны быть целыми числами.")
    conducted_at = form["conducted_at"].replace("T", " ")
    surface_state = form["surface_state"]
    try:
        with db() as conn:
            row = conn.execute("""
                INSERT INTO inspection (element_id, device_id, employee_id,
                                        conducted_at, surface_state, air_temp,
                                        surface_temp, water_mm, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'черновик')
                RETURNING id
            """, (element_id, device_id, employee_id, conducted_at, surface_state,
                  float(form["air_temp"] or 0), float(form["surface_temp"] or 0),
                  float(form["water_mm"] or 0))).fetchone()
            return redirect("/inspections/%d" % row["id"],
                            note="Обследование создано. Введите результаты замеров.")
    except psycopg.Error as exc:
        return redirect("/inspections/new?element_id=%d" % element_id, err=err_text(exc))


@app.get("/inspections/{inspection_id}", response_class=HTMLResponse)
def inspection_card(request: Request, inspection_id: int):
    with db() as conn:
        insp = conn.execute("""
            SELECT i.id, i.status, i.surface_state, i.air_temp, i.surface_temp,
                   i.water_mm, i.element_id, e.code AS element_code, e.kind,
                   d.kind AS device_kind, d.model AS device,
                   p.full_name AS employee,
                   to_char(i.conducted_at, 'DD.MM.YYYY HH24:MI') AS conducted_at
              FROM inspection i
              JOIN element e ON e.id = i.element_id
              JOIN device d ON d.id = i.device_id
              JOIN employee p ON p.id = i.employee_id
             WHERE i.id = %s
        """, (inspection_id,)).fetchone()
        if not insp:
            return page(request, "error.html", http=404,
                        title="Обследование не найдено",
                        message="Обследование с указанным номером отсутствует.")

        sections = conn.execute("""
            SELECT id, number, start_m, end_m FROM section
             WHERE element_id = %s ORDER BY number
        """, (insp["element_id"],)).fetchall()

        measurements = conn.execute("""
            SELECT section_id, direction, speed_kmh, friction, category
              FROM measurement WHERE inspection_id = %s
        """, (inspection_id,)).fetchall()

        levels = conn.execute("""
            SELECT n.*, d.kind AS device_kind
              FROM norm n
              JOIN (SELECT kind FROM device WHERE id = (
                    SELECT device_id FROM inspection WHERE id = %s)) d
                   ON d.kind = n.device_kind
             WHERE n.element_kind = %s
               AND (SELECT conducted_at FROM inspection WHERE id = %s)::date
                   <@ daterange(n.valid_from, n.valid_to, '[]')
             ORDER BY n.speed_kmh
        """, (inspection_id, insp["kind"], inspection_id)).fetchone()

        summary = conn.execute("""
            SELECT category, count(*) AS n FROM measurement
             WHERE inspection_id = %s GROUP BY category ORDER BY 2 DESC
        """, (inspection_id,)).fetchall()

    default_speed = 65 if insp["kind"] == "ИВПП" else 40
    meas = {}
    for m in measurements:
        meas[(m["section_id"], m["direction"])] = m
    for s in sections:
        s["meas"] = {d: meas.get((s["id"], d)) for d in ("A", "B")}

    return page(request, "inspection.html", title="Обследование №%d" % insp["id"],
                insp=insp, sections=sections, levels=levels, summary=summary,
                default_speed=default_speed)


@app.post("/inspections/{inspection_id}/measure")
async def inspection_measure(request: Request, inspection_id: int):
    form = await request.form()
    url = "/inspections/%d" % inspection_id
    try:
        with db() as conn:
            conn.execute("DELETE FROM measurement WHERE inspection_id = %s",
                         (inspection_id,))
            added = 0
            for key in form.keys():
                if not key.startswith("f_"):
                    continue
                _, sid, direction = key.split("_")
                value = (form.get(key) or "").strip()
                if not value:
                    continue
                speed = (form.get("v_%s_%s" % (sid, direction)) or "0").strip()
                conn.execute("""
                    INSERT INTO measurement (inspection_id, section_id, direction,
                                             speed_kmh, friction)
                    VALUES (%s, %s, %s, %s, %s)
                """, (inspection_id, int(sid), direction, int(speed), float(value)))
                added += 1
            if not added:
                conn.rollback()
                return redirect(url, err="Не введено ни одного значения сцепления.")
            return redirect(url, msg="Сохранено замеров: %d." % added)
    except (ValueError, psycopg.Error) as exc:
        return redirect(url, err=err_text(exc) if not isinstance(exc, ValueError)
                        else "Значение сцепления должно быть числом.")


@app.post("/inspections/{inspection_id}/complete")
def inspection_complete(request: Request, inspection_id: int):
    url = "/inspections/%d" % inspection_id
    try:
        with db() as conn:
            conn.execute("UPDATE inspection SET status = 'завершено' WHERE id = %s",
                         (inspection_id,))
        return redirect(url, msg="Обследование завершено. Результаты заблокированы для изменений.")
    except psycopg.Error as exc:
        return redirect(url, err=err_text(exc))


@app.post("/inspections/{inspection_id}/approve")
def inspection_approve(request: Request, inspection_id: int):
    url = "/inspections/%d" % inspection_id
    try:
        with db() as conn:
            conn.execute("UPDATE inspection SET status = 'утверждено' WHERE id = %s",
                         (inspection_id,))
        return redirect(url, msg="Обследование утверждено.")
    except psycopg.Error as exc:
        return redirect(url, err=err_text(exc))


@app.post("/inspections/{inspection_id}/delete")
def inspection_delete(request: Request, inspection_id: int):
    try:
        with db() as conn:
            conn.execute("DELETE FROM inspection WHERE id = %s", (inspection_id,))
        return redirect("/inspections", msg="Черновик обследования удалён.")
    except psycopg.Error as exc:
        return redirect("/inspections/%d" % inspection_id, err=err_text(exc))


@app.get("/defects", response_class=HTMLResponse)
def defects(request: Request, status: str = ""):
    with db() as conn:
        rows = conn.execute("""
            SELECT d.id, d.detected_on, d.status AS defect_status,
                   e.id AS element_id, e.code AS element_code,
                   s.number AS section_no, m.friction,
                   wo.id AS work_order_id, wo.status AS work_status, wo.planned_on
              FROM defect d
              JOIN measurement m ON m.id = d.measurement_id
              JOIN section s ON s.id = m.section_id
              JOIN element e ON e.id = s.element_id
              LEFT JOIN work_order wo ON wo.defect_id = d.id
             WHERE (CASE WHEN %(status)s::varchar IS NULL
                         THEN d.status IN ('открыто', 'в работе')
                         ELSE d.status = %(status)s::varchar END)
             ORDER BY d.detected_on, e.code
        """, {"status": status or None}).fetchall()
        employees = conn.execute(
            "SELECT id, full_name FROM employee ORDER BY full_name").fetchall()
    return page(request, "defects.html", title="Несоответствия", defects=rows,
                employees=employees, status=status,
                default_plan=date.today().isoformat())


@app.post("/defects/{defect_id}/order")
async def defect_order(request: Request, defect_id: int):
    form = await request.form()
    try:
        with db() as conn:
            conn.execute("""
                INSERT INTO work_order (defect_id, employee_id, planned_on, status)
                VALUES (%s, %s, %s, 'назначено')
            """, (defect_id, int(form["employee_id"]), form["planned_on"]))
        return redirect("/defects", msg="Мероприятие назначено.")
    except (ValueError, psycopg.Error) as exc:
        return redirect("/defects", err=err_text(exc) if not isinstance(exc, ValueError)
                        else "Проверьте плановую дату.")


@app.get("/work-orders", response_class=HTMLResponse)
def work_orders(request: Request):
    with db() as conn:
        orders = conn.execute("""
            SELECT w.id, w.status, w.planned_on, w.done_on, w.recheck_measurement_id,
                   d.detected_on, e.id AS element_id, e.code AS element_code,
                   s.number AS section_no, s.id AS section_id,
                   p.full_name AS employee
              FROM work_order w
              JOIN defect d ON d.id = w.defect_id
              JOIN measurement m ON m.id = d.measurement_id
              JOIN section s ON s.id = m.section_id
              JOIN element e ON e.id = s.element_id
              JOIN employee p ON p.id = w.employee_id
             ORDER BY (w.status = 'назначено') DESC, w.planned_on
        """).fetchall()

        for o in orders:
            o["rechecks"] = []
            if o["status"] == "выполнено":
                o["rechecks"] = conn.execute("""
                    SELECT m.id, i.conducted_at::date AS checked_on, m.friction, m.category
                      FROM measurement m
                      JOIN inspection i ON i.id = m.inspection_id
                      JOIN norm n ON n.id = m.norm_id
                     WHERE m.section_id = %s
                       AND i.conducted_at::date >= %s
                       AND m.friction >= n.level_plan
                       AND i.status <> 'черновик'
                     ORDER BY i.conducted_at
                """, (o["section_id"], o["done_on"])).fetchall()
    return page(request, "work_orders.html", title="Мероприятия", orders=orders)


@app.post("/work-orders/{order_id}/done")
async def work_order_done(request: Request, order_id: int):
    form = await request.form()
    try:
        with db() as conn:
            conn.execute("""
                UPDATE work_order SET status = 'выполнено', done_on = %s
                 WHERE id = %s AND status = 'назначено'
            """, (form["done_on"], order_id))
        return redirect("/work-orders", msg="Работы отмечены выполненными. Требуется повторный замер.")
    except psycopg.Error as exc:
        return redirect("/work-orders", err=err_text(exc))


@app.post("/work-orders/{order_id}/confirm")
async def work_order_confirm(request: Request, order_id: int):
    form = await request.form()
    try:
        with db() as conn:
            conn.execute("""
                UPDATE work_order
                   SET status = 'подтверждено', recheck_measurement_id = %s
                 WHERE id = %s AND status = 'выполнено'
            """, (int(form["recheck_measurement_id"]), order_id))
        return redirect("/work-orders", msg="Мероприятие подтверждено повторным замером.")
    except (ValueError, psycopg.Error) as exc:
        return redirect("/work-orders", err=err_text(exc)
                        if not isinstance(exc, ValueError) else "Выберите повторный замер.")


# ------------------------------- отчёты -----------------------------------
STATE_SQL = """
    SELECT element_code, element_kind, section_no, checked_on, friction,
           category, COALESCE(defect_status, '—') AS defect_status
      FROM v_section_state
     WHERE (%(kind)s::varchar IS NULL OR element_kind = %(kind)s::varchar)
       AND (%(category)s::varchar IS NULL OR category = %(category)s::varchar)
     ORDER BY CASE category WHEN 'недопустимо' THEN 0
                            WHEN 'планирование работ' THEN 1
                            WHEN 'норма' THEN 2 ELSE 3 END,
              element_code, section_no
"""

SUMMARY_SQL = """
    WITH fact AS (
        SELECT e.code, e.kind,
               count(DISTINCT i.id) AS inspections,
               count(*) AS measurements,
               avg(m.friction) AS avg_friction,
               count(*) FILTER (WHERE m.category = 'недопустимо') AS bad
          FROM measurement m
          JOIN inspection i ON i.id = m.inspection_id
          JOIN section s ON s.id = m.section_id
          JOIN element e ON e.id = s.element_id
         WHERE i.conducted_at >= %(date_from)s::date
           AND i.conducted_at < %(date_to)s::date + 1
           AND i.status <> 'черновик'
         GROUP BY e.code, e.kind
    ), def AS (
        SELECT e.code, count(*) AS n
          FROM defect d
          JOIN measurement m ON m.id = d.measurement_id
          JOIN inspection i ON i.id = m.inspection_id
          JOIN section s ON s.id = m.section_id
          JOIN element e ON e.id = s.element_id
         WHERE i.conducted_at >= %(date_from)s::date
           AND i.conducted_at < %(date_to)s::date + 1
         GROUP BY e.code
    )
    SELECT f.code AS element, f.kind,
           f.inspections, f.measurements,
           round(f.avg_friction, 3) AS avg_friction,
           round(100.0 * f.bad / f.measurements, 1) AS bad_percent,
           COALESCE(df.n, 0) AS defects
      FROM fact f LEFT JOIN def df ON df.code = f.code
    UNION ALL
    SELECT 'ИТОГО', NULL, sum(inspections), sum(measurements),
           round(sum(avg_friction * measurements) / sum(measurements), 3),
           round(100.0 * sum(bad) / sum(measurements), 1),
           sum(COALESCE(df.n, 0))
      FROM fact f LEFT JOIN def df ON df.code = f.code
     ORDER BY 1
"""

PROBLEM_SQL = """
    WITH state AS (
        SELECT v.*, e.period_days,
               %(control_date)s::date - v.checked_on AS days_since
          FROM v_section_state v
          JOIN element e ON e.code = v.element_code
    )
    SELECT element_code, section_no,
           CASE WHEN checked_on IS NULL THEN 'обследование не выполнялось'
                WHEN days_since > period_days THEN 'обследование просрочено'
                ELSE 'снижение сцепления не устранено' END AS reason,
           checked_on, friction, days_since AS days
      FROM state
     WHERE checked_on IS NULL
        OR days_since > period_days
        OR (category = 'недопустимо' AND days_since > %(threshold)s::int)
     ORDER BY element_code, section_no
"""


def csv_response(filename, header, rows):
    buf = io.StringIO()
    buf.write("\ufeff")
    buf.write(";".join(header) + "\r\n")
    for r in rows:
        buf.write(";".join("" if v is None else str(v).replace(";", ",") for v in r) + "\r\n")
    return StreamingResponse(
        iter([buf.getvalue().encode("utf-8")]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="%s"' % filename})


def xlsx_response(filename, header, rows, title):
    wb = Workbook()
    ws = wb.active
    ws.title = title
    ws.append(header)
    for r in rows:
        ws.append(list(r))
    widths = [16, 10, 14, 14, 12, 16, 14]
    for i, w in enumerate(widths[:len(header)], start=1):
        ws.column_dimensions[chr(64 + i)].width = w
    stream = io.BytesIO()
    wb.save(stream)
    stream.seek(0)
    return Response(
        content=stream.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="%s"' % filename})


@app.get("/reports/state", response_class=HTMLResponse)
def report_state(request: Request, kind: str = "", category: str = "",
                 format: str = ""):
    params = {"kind": kind or None, "category": category or None}
    with db() as conn:
        rows = conn.execute(STATE_SQL, params).fetchall()
    if format == "csv":
        return csv_response(
            "sostoyanie.csv",
            ["Элемент", "Тип", "Участок", "Обследовано", "Сцепление", "Категория", "Несоответствие"],
            [(r["element_code"], r["element_kind"], r["section_no"], r["checked_on"],
              r["friction"], r["category"], r["defect_status"]) for r in rows])
    return page(request, "report_state.html", title="Текущее состояние",
                rows=rows, kind=kind, category=category)


@app.get("/reports/summary", response_class=HTMLResponse)
def report_summary(request: Request, date_from: str = "", date_to: str = "",
                   format: str = ""):
    date_from = date_from or "2025-07-01"
    date_to = date_to or date.today().isoformat()
    with db() as conn:
        rows = conn.execute(SUMMARY_SQL,
                            {"date_from": date_from, "date_to": date_to}).fetchall()
    if format == "xlsx":
        return xlsx_response(
            "itogi.xlsx",
            ["Элемент", "Тип", "Обследований", "Замеров", "Среднее",
             "Не ниже минимума, %", "Несоответствий"],
            [(r["element"], r["kind"], r["inspections"], r["measurements"],
              float(r["avg_friction"]), round(100 - r["bad_percent"], 1), r["defects"])
             for r in rows], "Итоги")
    return page(request, "report_summary.html", title="Итоги за период",
                rows=rows, date_from=date_from, date_to=date_to)


@app.get("/reports/problem", response_class=HTMLResponse)
def report_problem(request: Request, control_date: str = "", threshold: int = 30,
                   format: str = ""):
    control_date = control_date or date.today().isoformat()
    params = {"control_date": control_date, "threshold": threshold}
    with db() as conn:
        rows = conn.execute(PROBLEM_SQL, params).fetchall()
    if format == "csv":
        return csv_response(
            "problemy.csv",
            ["Элемент", "Участок", "Причина", "Последнее обследование", "Сцепление", "Дней"],
            [(r["element_code"], r["section_no"], r["reason"], r["checked_on"],
              r["friction"], r["days"]) for r in rows])
    return page(request, "report_problem.html", title="Проблемные участки",
                rows=rows, control_date=control_date, threshold=threshold)


@app.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = ""):
    elements, sections = [], []
    if q:
        num = int(q) if q.strip().isdigit() else None
        with db() as conn:
            elements = conn.execute("""
                SELECT id, code, kind, name, surface, length_m FROM element
                 WHERE code ILIKE %(like)s OR name ILIKE %(like)s
                 ORDER BY code
            """, {"like": "%" + q + "%"}).fetchall()
            sections = conn.execute("""
                SELECT s.id, s.number, s.start_m, s.end_m,
                       e.id AS element_id, e.code AS element_code,
                       v.checked_on, v.category
                  FROM section s
                  JOIN element e ON e.id = s.element_id
                  LEFT JOIN v_section_state v ON v.section_id = s.id
                 WHERE (%(num)s::int IS NOT NULL AND s.number = %(num)s::int)
                    OR e.code ILIKE %(like)s
                 ORDER BY e.code, s.number
                 LIMIT 60
            """, {"num": num, "like": "%" + q + "%"}).fetchall()
    return page(request, "search.html", title="Поиск",
                q=q, elements=elements, sections=sections)


@app.get("/health")
def health():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}

# -*- coding: utf-8 -*-
"""Тестовые случаи Т-01 … Т-16."""

import io

import psycopg
import pytest
from openpyxl import load_workbook

TEST_DSN = "host=localhost port=55432 dbname=arm_friction_test user=postgres"


def sec(conn, code, number):
    return conn.execute("""
        SELECT s.id FROM section s
          JOIN element e ON e.id = s.element_id
         WHERE e.code = %s AND s.number = %s
    """, (code, number)).fetchone()[0]


def create_inspection(client, element_id=11, device_id=1, date="2026-12-08T09:30"):
    r = client.post("/inspections", data={
        "element_id": element_id, "device_id": device_id, "employee_id": 1,
        "conducted_at": date, "surface_state": "сухая",
        "air_temp": "-2", "surface_temp": "-4", "water_mm": "0",
    }, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].split("?")[0].rstrip("/").split("/")[-1])


def measure(client, insp_id, values):
    data = {}
    for (sid, direction), friction in values.items():
        data["f_%d_%s" % (sid, direction)] = str(friction)
        data["v_%d_%s" % (sid, direction)] = "40"
    return client.post("/inspections/%d/measure" % insp_id, data=data,
                       follow_redirects=False)


# Т-01. Полный рабочий процесс.
def test_full_process(client, conn):
    insp_id = create_inspection(client)
    s1, s2 = sec(conn, "МС-2", 1), sec(conn, "МС-2", 2)
    r = measure(client, insp_id, {(s1, "A"): 0.700, (s1, "B"): 0.690,
                                  (s2, "A"): 0.660, (s2, "B"): 0.420})
    assert r.status_code == 303 and "err=" not in r.headers["location"]

    r = client.post("/inspections/%d/complete" % insp_id, follow_redirects=False)
    assert "err=" not in r.headers["location"]
    r = client.post("/inspections/%d/approve" % insp_id, follow_redirects=False)
    assert "err=" not in r.headers["location"]

    row = conn.execute("""
        SELECT i.status, count(m.id) AS n,
               count(d.id) AS defects,
               max(m.category) FILTER (WHERE m.category = 'недопустимо') AS bad
          FROM inspection i
          LEFT JOIN measurement m ON m.inspection_id = i.id
          LEFT JOIN defect d ON d.measurement_id = m.id
         WHERE i.id = %s
         GROUP BY i.status
    """, (insp_id,)).fetchone()
    assert row[0] == "утверждено"
    assert row[1] == 4
    assert row[2] == 1
    conn.rollback()


# Т-02. Сохранение после перезапуска приложения.
def test_persistence_after_restart(client, conn):
    from fastapi.testclient import TestClient
    import main

    insp_id = create_inspection(client)
    sids = [r[0] for r in conn.execute("""
        SELECT s.id FROM section s WHERE s.element_id = 11 ORDER BY s.number
    """).fetchall()]
    measure(client, insp_id, {(sid, d): 0.700 for sid in sids for d in ("A", "B")})
    client.post("/inspections/%d/complete" % insp_id, follow_redirects=False)

    with psycopg.connect(TEST_DSN) as check:
        status = check.execute("SELECT status FROM inspection WHERE id = %s",
                               (insp_id,)).fetchone()[0]
    assert status == "завершено"

    with TestClient(main.app) as restarted:
        page = restarted.get("/inspections/%d" % insp_id)
    assert page.status_code == 200
    assert "завершено" in page.text


# Т-03. Пропуск обязательного поля.
def test_required_field_missing(client, conn):
    before = conn.execute("SELECT count(*) FROM inspection").fetchone()[0]
    r = client.post("/inspections", data={
        "element_id": 11, "employee_id": 1, "conducted_at": "2026-12-08T09:30",
        "surface_state": "сухая",
    })
    assert r.status_code == 422
    after = conn.execute("SELECT count(*) FROM inspection").fetchone()[0]
    assert after == before
    conn.rollback()


# Т-04. Недопустимое значение сцепления.
def test_invalid_friction_value(client, conn):
    insp_id = create_inspection(client)
    s1 = sec(conn, "МС-2", 1)
    r = measure(client, insp_id, {(s1, "A"): 1.5})
    assert r.status_code == 303
    assert "err=" in r.headers["location"]
    n = conn.execute("SELECT count(*) FROM measurement WHERE inspection_id = %s",
                     (insp_id,)).fetchone()[0]
    assert n == 0
    conn.rollback()


# Т-05. Дубликат уникального значения (номер участка).
def test_duplicate_section_number(client, conn):
    before = conn.execute("SELECT count(*) FROM section").fetchone()[0]
    r = client.post("/elements/3/sections", data={
        "number": 1, "start_m": 900, "end_m": 1500,
    }, follow_redirects=False)
    assert r.status_code == 303
    assert "err=" in r.headers["location"]
    after = conn.execute("SELECT count(*) FROM section").fetchone()[0]
    assert after == before
    conn.rollback()


# Т-06. Запись с несуществующим внешним ключом.
def test_foreign_key_violation(conn):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO section (element_id, number, start_m, end_m) "
                     "VALUES (999, 1, 0, 100)")
    conn.rollback()


# Т-07. Удаление разрешённой записи (черновик).
def test_delete_draft(client, conn):
    insp_id = create_inspection(client)
    s1 = sec(conn, "МС-2", 1)
    measure(client, insp_id, {(s1, "A"): 0.700})
    r = client.post("/inspections/%d/delete" % insp_id, follow_redirects=False)
    assert r.status_code == 303
    n = conn.execute("SELECT count(*) FROM inspection WHERE id = %s",
                     (insp_id,)).fetchone()[0]
    m = conn.execute("SELECT count(*) FROM measurement WHERE inspection_id = %s",
                     (insp_id,)).fetchone()[0]
    assert n == 0 and m == 0
    conn.rollback()


# Т-08. Попытка удаления записи, необходимой связанным данным.
def test_delete_restricted(client, conn):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("DELETE FROM element WHERE code = 'РД-1'")
    conn.rollback()


# Т-09. Поиск, фильтры и сортировка.
def test_search_filters_and_sort(client):
    page = client.get("/elements?kind=%D0%A0%D0%94")
    text = page.text
    assert page.status_code == 200
    assert "РД-1" in text and "ИВПП-1" not in text
    assert text.index("РД-1") < text.index("РД-2") < text.index("РД-7")

    page = client.get("/inspections?status=%D1%83%D1%82%D0%B2%D0%B5%D1%80%D0%B6%D0%B4%D0%B5%D0%BD%D0%BE")
    assert "черновик</span>" not in page.text
    assert "утверждено</span>" in page.text


# Т-10. Отсутствие результатов поиска.
def test_search_empty(client):
    page = client.get("/search?q=ZZZ")
    assert "Элементы не найдены" in page.text
    assert "Участки не найдены" in page.text
    page = client.get("/elements?q=ZZZ")
    assert "не найдено" in page.text


# Т-11. Оперативный отчёт и выгрузка CSV.
def test_report_state(client):
    page = client.get("/reports/state?kind=%D0%A0%D0%94")
    assert page.status_code == 200
    assert page.text.count("<tr") == 24       # 23 участка + строка заголовка
    assert "недопустимо" in page.text
    csv = client.get("/reports/state?kind=%D0%A0%D0%94&format=csv")
    assert csv.status_code == 200
    body = csv.content.decode("utf-8-sig")
    assert csv.content.startswith(b"\xef\xbb\xbf")
    assert body.splitlines()[0].startswith("Элемент;Тип;Участок")
    assert len(body.strip().splitlines()) == 24


# Т-12. Сводный отчёт: границы периода и итоговая строка.
def test_report_summary_period_bounds(client):
    xlsx = client.get("/reports/summary?date_from=2026-10-05"
                      "&date_to=2026-10-05&format=xlsx")
    assert xlsx.status_code == 200
    wb = load_workbook(io.BytesIO(xlsx.content))
    ws = wb.active
    rows = {r[0]: r for r in ws.iter_rows(min_row=2, values_only=True)}
    assert "ИВПП-1" in rows
    assert rows["ИВПП-1"][3] == 8              # восемь замеров за один день
    assert rows["ИТОГО"][3] == 8

    full = client.get("/reports/summary?date_from=2025-07-01"
                      "&date_to=2026-12-07&format=xlsx")
    wb = load_workbook(io.BytesIO(full.content))
    total = {r[0]: r for r in wb.active.iter_rows(min_row=2, values_only=True)}["ИТОГО"]
    assert total[3] == 254
    assert total[6] == 20


# Т-13. Проблемный отчёт: контрольная дата и порог.
def test_report_problem(client):
    page = client.get("/reports/problem?control_date=2026-12-07&threshold=30")
    assert "снижение сцепления не устранено" in page.text
    assert "обследование просрочено" in page.text
    assert "обследование не выполнялось" in page.text
    assert page.text.count("<tr") == 11        # 10 записей + заголовок

    page = client.get("/reports/problem?control_date=2026-12-07&threshold=200")
    assert "<td>снижение сцепления не устранено</td>" not in page.text
    assert "обследование просрочено" in page.text


# Т-14. Откат транзакции при ошибке на промежуточном шаге.
def test_transaction_rollback(client, conn):
    insp_id = create_inspection(client)
    s1 = sec(conn, "МС-2", 1)
    r = measure(client, insp_id, {(s1, "A"): 0.700})
    assert "err=" not in r.headers["location"]

    r = measure(client, insp_id, {(s1, "A"): 0.710, (s1, "B"): 1.9})
    assert "err=" in r.headers["location"]

    value = conn.execute("""SELECT friction FROM measurement
                             WHERE inspection_id = %s AND section_id = %s
                               AND direction = 'A'""",
                         (insp_id, s1)).fetchone()[0]
    assert float(value) == pytest.approx(0.700)
    conn.rollback()


# Т-15. Недоступность базы данных.
def test_database_unavailable(client, app_module, monkeypatch):
    monkeypatch.setattr(app_module, "DSN",
                        "host=localhost port=59999 dbname=x user=postgres "
                        "connect_timeout=1")
    page = client.get("/health")
    assert page.status_code == 503
    assert "Нет связи с базой данных" in page.text


# Т-16. Подтверждение мероприятия без повторного замера отклоняется.
def test_work_order_requires_recheck(conn):
    with pytest.raises(psycopg.errors.CheckViolation) as info:
        conn.execute("UPDATE work_order SET status = 'подтверждено' WHERE id = 11")
    assert "повторного замера" in str(info.value)
    conn.rollback()

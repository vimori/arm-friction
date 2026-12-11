-- 06_reports.sql
-- Запросы трёх обязательных отчётов. Параметры передаются приложением
-- через psycopg; в комментариях указаны значения для демонстрации.

-- R1. Оперативный отчёт «Текущее состояние покрытий».
-- Параметры: %(kind)s — тип элемента (NULL — все), %(category)s — категория
-- (NULL — все). Демонстрация: kind = 'РД', category = NULL.
SELECT element_code            AS элемент,
       element_kind            AS тип,
       section_no              AS участок,
       checked_on              AS обследовано,
       friction                AS сцепление,
       category                AS категория,
       COALESCE(defect_status, '—') AS несоответствие
  FROM v_section_state
 WHERE (%(kind)s::varchar IS NULL OR element_kind = %(kind)s::varchar)
   AND (%(category)s::varchar IS NULL OR category = %(category)s::varchar)
 ORDER BY CASE category WHEN 'недопустимо' THEN 0
                        WHEN 'планирование работ' THEN 1
                        WHEN 'норма' THEN 2 ELSE 3 END,
          element_code, section_no;

-- R2. Сводный отчёт «Итоги контроля за период».
-- Параметры: %(date_from)s, %(date_to)s — границы периода.
-- Демонстрация: 2025-07-01 .. 2026-12-07.
WITH fact AS (
    SELECT e.code, e.kind,
           count(DISTINCT i.id) AS insp,
           count(*)             AS meas,
           avg(m.friction)      AS avg_f,
           count(*) FILTER (WHERE m.category = 'недопустимо') AS bad
      FROM measurement m
      JOIN inspection i ON i.id = m.inspection_id
      JOIN section s    ON s.id = m.section_id
      JOIN element e    ON e.id = s.element_id
     WHERE i.conducted_at >= %(date_from)s::date
       AND i.conducted_at <  %(date_to)s::date + 1
       AND i.status <> 'черновик'
     GROUP BY e.code, e.kind
), def AS (
    SELECT e.code, count(*) AS n
      FROM defect d
      JOIN measurement m ON m.id = d.measurement_id
      JOIN inspection i  ON i.id = m.inspection_id
      JOIN section s     ON s.id = m.section_id
      JOIN element e     ON e.id = s.element_id
     WHERE i.conducted_at >= %(date_from)s::date
       AND i.conducted_at <  %(date_to)s::date + 1
     GROUP BY e.code
)
SELECT f.code                     AS элемент,
       f.kind                     AS тип,
       f.insp                     AS обследований,
       f.meas                     AS замеров,
       round(f.avg_f, 3)          AS среднее,
       round(100.0 * f.bad / f.meas, 1) AS недопустимых_проц,
       COALESCE(df.n, 0)          AS несоответствий
  FROM fact f
  LEFT JOIN def df ON df.code = f.code
UNION ALL
SELECT 'ИТОГО', NULL,
       sum(insp), sum(meas),
       round(sum(avg_f * meas) / sum(meas), 3),
       round(100.0 * sum(bad) / sum(meas), 1),
       sum(COALESCE(df.n, 0))
  FROM fact f
  LEFT JOIN def df ON df.code = f.code
 ORDER BY 1;

-- R3. Проблемный отчёт «Участки, требующие мероприятий».
-- Параметры: %(control_date)s — контрольная дата, %(threshold)s — допустимый
-- срок устранения несоответствия, сут.
-- Демонстрация: control_date = '2026-12-07', threshold = 30.
WITH state AS (
    SELECT v.*, e.period_days,
           %(control_date)s::date - v.checked_on AS days_since
      FROM v_section_state v
      JOIN element e ON e.code = v.element_code
)
SELECT element_code                                   AS элемент,
       section_no                                     AS участок,
       CASE WHEN checked_on IS NULL
                 THEN 'обследование не выполнялось'
            WHEN days_since > period_days
                 THEN 'обследование просрочено'
            ELSE 'снижение сцепления не устранено'
       END                                            AS причина,
       checked_on                                     AS последнее,
       friction                                       AS сцепление,
       days_since                                     AS дней
  FROM state
 WHERE checked_on IS NULL
    OR days_since > period_days
    OR (category = 'недопустимо' AND days_since > %(threshold)s::int)
 ORDER BY element_code, section_no;

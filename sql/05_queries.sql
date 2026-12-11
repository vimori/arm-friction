-- 05_queries.sql
-- Обязательный набор запросов. В приложении параметры передаются
-- через psycopg (%(name)s); ниже приведены значения для демонстрации.
-- Q10-Q12 выполняются в транзакции с откатом, чтобы не изменять
-- демонстрационный набор данных.

-- Q1. История замеров участка (выборка с условиями и сортировкой).
-- Параметры: код элемента, номер участка.
SELECT i.conducted_at::date AS дата,
       m.direction          AS напр,
       m.speed_kmh          AS скорость,
       m.friction           AS сцепление,
       m.category           AS категория
  FROM measurement m
  JOIN inspection i ON i.id = m.inspection_id
  JOIN section s    ON s.id = m.section_id
  JOIN element e    ON e.id = s.element_id
 WHERE e.code = 'РД-1'
   AND s.number = 2
   AND i.status <> 'черновик'
 ORDER BY i.conducted_at DESC, m.direction;

-- Q2. Поиск обследований по состоянию поверхности и периоду
-- (выборка с условиями и сортировкой).
-- Параметры: перечень состояний, начало периода.
SELECT i.id           AS номер,
       e.code         AS элемент,
       i.conducted_at::date AS дата,
       i.surface_state AS состояние,
       i.status       AS статус
  FROM inspection i
  JOIN element e ON e.id = i.element_id
 WHERE i.surface_state IN ('мокрая', 'влажная')
   AND i.conducted_at >= '2026-01-01'
 ORDER BY i.conducted_at DESC, e.code;

-- Q3. Текущее состояние рулёжных дорожек (соединение пяти таблиц).
-- Параметр: тип элемента.
SELECT e.code            AS элемент,
       s.number          AS участок,
       i.conducted_at::date AS дата,
       m.direction       AS напр,
       m.friction        AS сцепление,
       m.category        AS категория,
       n.level_plan      AS уровень_планирования,
       n.level_min       AS минимальный_уровень
  FROM element e
  JOIN section s     ON s.element_id = e.id
  JOIN measurement m ON m.section_id = s.id
  JOIN inspection i  ON i.id = m.inspection_id
  JOIN norm n        ON n.id = m.norm_id
 WHERE e.kind = 'РД'
   AND i.status <> 'черновик'
   AND i.conducted_at = (SELECT max(i2.conducted_at)
                           FROM measurement m2
                           JOIN inspection i2 ON i2.id = m2.inspection_id
                          WHERE m2.section_id = s.id
                            AND i2.status <> 'черновик')
 ORDER BY e.code, s.number, m.direction;

-- Q4. Открытые несоответствия с местом выявления (соединение таблиц).
SELECT d.id          AS номер,
       e.code        AS элемент,
       s.number      AS участок,
       d.detected_on AS выявлено,
       d.status      AS состояние,
       i.conducted_at::date AS обследование
  FROM defect d
  JOIN measurement m ON m.id = d.measurement_id
  JOIN section s     ON s.id = m.section_id
  JOIN element e     ON e.id = s.element_id
  JOIN inspection i  ON i.id = m.inspection_id
 WHERE d.status IN ('открыто', 'в работе')
 ORDER BY d.detected_on, e.code;

-- Q5. Незавершённые мероприятия (соединение таблиц).
-- Параметр: состояние мероприятия.
SELECT w.id          AS номер,
       e.code        AS элемент,
       s.number      AS участок,
       d.detected_on AS выявлено,
       emp.full_name AS исполнитель,
       w.planned_on  AS план,
       w.done_on     AS выполнено,
       w.status      AS состояние
  FROM work_order w
  JOIN defect d      ON d.id = w.defect_id
  JOIN measurement m ON m.id = d.measurement_id
  JOIN section s     ON s.id = m.section_id
  JOIN element e     ON e.id = s.element_id
  JOIN employee emp  ON emp.id = w.employee_id
 WHERE w.status IN ('назначено', 'выполнено')
 ORDER BY w.planned_on;

-- Q6. Сводные показатели по элементам за период (агрегирование).
-- Параметры: начало и конец периода.
SELECT e.code                    AS элемент,
       e.kind                    AS тип,
       count(DISTINCT i.id)      AS обследований,
       count(*)                  AS замеров,
       round(avg(m.friction), 3) AS среднее,
       min(m.friction)           AS минимум
  FROM measurement m
  JOIN inspection i ON i.id = m.inspection_id
  JOIN section s    ON s.id = m.section_id
  JOIN element e    ON e.id = s.element_id
 WHERE i.conducted_at >= '2025-07-01'
   AND i.conducted_at <  '2026-12-08'
   AND i.status <> 'черновик'
 GROUP BY e.code, e.kind
 ORDER BY e.code;

-- Q7. Участки с повторными нарушениями (агрегирование с HAVING).
SELECT e.code          AS элемент,
       s.number        AS участок,
       count(*)        AS нарушений,
       min(m.friction) AS минимум
  FROM measurement m
  JOIN inspection i ON i.id = m.inspection_id
  JOIN section s    ON s.id = m.section_id
  JOIN element e    ON e.id = s.element_id
 WHERE m.category = 'недопустимо'
   AND i.status <> 'черновик'
 GROUP BY e.code, s.number
HAVING count(*) >= 2
 ORDER BY нарушений DESC, e.code, s.number;

-- Q8. Просроченные обследования на контрольную дату (CTE).
-- Параметр: контрольная дата.
WITH last_insp AS (
    SELECT e.id, e.code, e.period_days,
           max(i.conducted_at::date) AS last_date
      FROM element e
      JOIN inspection i ON i.element_id = e.id
     WHERE i.status IN ('завершено', 'утверждено')
     GROUP BY e.id, e.code, e.period_days
)
SELECT code        AS элемент,
       last_date   AS последнее,
       period_days AS периодичность,
       '2026-12-07'::date - last_date AS дней_назад
  FROM last_insp
 WHERE '2026-12-07'::date - last_date > period_days
 ORDER BY 4 DESC;

-- Q9. Элементы без обследований за последние 90 дней (NOT EXISTS).
-- Параметры: контрольная дата, глубина проверки.
SELECT e.code        AS элемент,
       e.kind        AS тип,
       e.period_days AS периодичность
  FROM element e
 WHERE NOT EXISTS (
       SELECT 1
         FROM inspection i
        WHERE i.element_id = e.id
          AND i.status IN ('завершено', 'утверждено')
          AND i.conducted_at > '2026-12-07'::date - 90
       )
 ORDER BY e.code;

-- Q10. Регистрация обследования (INSERT ... RETURNING).
BEGIN;
INSERT INTO inspection (element_id, device_id, employee_id, conducted_at,
                        surface_state, air_temp, surface_temp, water_mm, status)
VALUES (3, 1, 1, '2026-12-08 09:30+03', 'сухая', -1, -3, 0, 'черновик')
RETURNING id, element_id, to_char(conducted_at, 'DD.MM.YYYY HH24:MI') AS начало,
          status;
ROLLBACK;

-- Q11. Отметка выполнения мероприятия (UPDATE по состоянию).
-- Параметры: номер мероприятия, дата выполнения.
BEGIN;
UPDATE work_order
   SET status = 'выполнено', done_on = '2026-12-02'
 WHERE id = 6
   AND status = 'назначено'
RETURNING id, status, done_on;
ROLLBACK;

-- Q12. Удаление черновика обследования (DELETE).
-- Параметр: номер обследования.
BEGIN;
DELETE FROM inspection
 WHERE id = 38
   AND status = 'черновик'
RETURNING id, element_id, status;
ROLLBACK;

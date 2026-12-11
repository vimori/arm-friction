-- 04_views.sql
-- Представления, используемые интерфейсом и отчётами.

-- Текущее состояние участков: последний замер по каждому участку
-- (черновики не учитываются).
CREATE OR REPLACE VIEW v_section_state AS
WITH last_meas AS (
    SELECT DISTINCT ON (m.section_id)
           m.section_id, m.id AS measurement_id, m.friction, m.category,
           i.id AS inspection_id, i.conducted_at::date AS checked_on
      FROM measurement m
      JOIN inspection i ON i.id = m.inspection_id
     WHERE i.status <> 'черновик'
     ORDER BY m.section_id, i.conducted_at DESC, m.id DESC
)
SELECT s.id            AS section_id,
       e.id            AS element_id,
       e.code          AS element_code,
       e.kind          AS element_kind,
       s.number        AS section_no,
       l.checked_on,
       l.friction,
       l.category,
       d.id            AS defect_id,
       d.status        AS defect_status
  FROM section s
  JOIN element e ON e.id = s.element_id
  LEFT JOIN last_meas l ON l.section_id = s.id
  LEFT JOIN defect d ON d.measurement_id = l.measurement_id;

COMMENT ON VIEW v_section_state IS
    'Последний замер по каждому участку с категорией и состоянием несоответствия';

-- Открытые несоответствия с контекстом участка и мероприятия.
CREATE OR REPLACE VIEW v_open_defects AS
SELECT d.id               AS defect_id,
       d.detected_on,
       d.status           AS defect_status,
       e.code             AS element_code,
       e.kind             AS element_kind,
       s.number           AS section_no,
       m.friction,
       m.category,
       i.conducted_at::date AS checked_on,
       wo.id              AS work_order_id,
       wo.planned_on,
       wo.status          AS work_status,
       current_date - d.detected_on AS days_open
  FROM defect d
  JOIN measurement m ON m.id = d.measurement_id
  JOIN inspection i  ON i.id = m.inspection_id
  JOIN section s     ON s.id = m.section_id
  JOIN element e     ON e.id = s.element_id
  LEFT JOIN work_order wo ON wo.defect_id = d.id
 WHERE d.status IN ('открыто', 'в работе');

COMMENT ON VIEW v_open_defects IS
    'Несоответствия, по которым не завершены мероприятия';

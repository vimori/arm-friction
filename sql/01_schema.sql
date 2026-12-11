-- 01_schema.sql
-- Схема базы данных АРМ специалиста по контролю фрикционных характеристик
-- рулёжных дорожек. СУБД PostgreSQL 16.

CREATE EXTENSION IF NOT EXISTS btree_gist;

DROP TABLE IF EXISTS work_order, defect, measurement, inspection, norm,
                     verification, device, employee, section, element CASCADE;
DROP FUNCTION IF EXISTS fn_section_limits() CASCADE;

-- 1. Справочник элементов аэродрома ---------------------------------------
CREATE TABLE element (
    id          bigserial PRIMARY KEY,
    code        varchar(16)  NOT NULL UNIQUE,
    kind        varchar(8)   NOT NULL CHECK (kind IN ('ИВПП', 'РД', 'МС')),
    name        varchar(120) NOT NULL,
    surface     varchar(40)  NOT NULL,
    length_m    int          NOT NULL CHECK (length_m > 0),
    period_days int          NOT NULL CHECK (period_days > 0)
);

-- 2. Участки элемента ------------------------------------------------------
CREATE TABLE section (
    id         bigserial PRIMARY KEY,
    element_id bigint NOT NULL REFERENCES element (id) ON DELETE RESTRICT,
    number     int    NOT NULL CHECK (number > 0),
    start_m    int    NOT NULL CHECK (start_m >= 0),
    end_m      int    NOT NULL CHECK (end_m > start_m),
    CONSTRAINT section_number_uq UNIQUE (element_id, number),
    CONSTRAINT section_range_ex EXCLUDE USING gist (
        element_id WITH =, int4range(start_m, end_m) WITH &&)
);

-- 3. Средства измерений ----------------------------------------------------
CREATE TABLE device (
    id        bigserial PRIMARY KEY,
    kind      varchar(40) NOT NULL,
    model     varchar(60) NOT NULL,
    serial_no varchar(30) NOT NULL UNIQUE
);

-- 4. Поверка средства измерения -------------------------------------------
CREATE TABLE verification (
    id          bigserial PRIMARY KEY,
    device_id   bigint      NOT NULL REFERENCES device (id) ON DELETE RESTRICT,
    doc_no      varchar(30) NOT NULL UNIQUE,
    verified_on date        NOT NULL,
    valid_until date        NOT NULL,
    CONSTRAINT verification_dates_chk CHECK (valid_until > verified_on)
);

-- 5. Специалисты ------------------------------------------------------------
CREATE TABLE employee (
    id        bigserial PRIMARY KEY,
    full_name varchar(120) NOT NULL,
    position  varchar(60)  NOT NULL
);

-- 6. Нормативы сцепления ----------------------------------------------------
CREATE TABLE norm (
    id           bigserial PRIMARY KEY,
    device_kind  varchar(40) NOT NULL,
    speed_kmh    smallint    NOT NULL CHECK (speed_kmh > 0),
    element_kind varchar(8)  NOT NULL CHECK (element_kind IN ('ИВПП', 'РД', 'МС')),
    level_new    numeric(4,3) NOT NULL CHECK (level_new BETWEEN 0 AND 1),
    level_plan   numeric(4,3) NOT NULL CHECK (level_plan BETWEEN 0 AND 1
                                             AND level_plan <= level_new),
    level_min    numeric(4,3) NOT NULL CHECK (level_min BETWEEN 0 AND 1
                                             AND level_min <= level_plan),
    source       varchar(120) NOT NULL,
    valid_from   date NOT NULL,
    valid_to     date,
    CONSTRAINT norm_uq UNIQUE (device_kind, speed_kmh, element_kind, valid_from),
    CONSTRAINT norm_dates_chk CHECK (valid_to IS NULL OR valid_to > valid_from),
    CONSTRAINT norm_period_ex EXCLUDE USING gist (
        device_kind WITH =, speed_kmh WITH =, element_kind WITH =,
        daterange(valid_from, valid_to, '[]') WITH &&)
);

-- 7. Обследование -----------------------------------------------------------
CREATE TABLE inspection (
    id            bigserial    PRIMARY KEY,
    element_id    bigint       NOT NULL REFERENCES element (id) ON DELETE RESTRICT,
    device_id     bigint       NOT NULL REFERENCES device (id) ON DELETE RESTRICT,
    employee_id   bigint       NOT NULL REFERENCES employee (id) ON DELETE RESTRICT,
    conducted_at  timestamptz  NOT NULL,
    surface_state varchar(20)  NOT NULL CHECK (surface_state IN
                     ('сухая', 'влажная', 'мокрая', 'слякоть', 'снег', 'лёд')),
    air_temp      numeric(4,1) CHECK (air_temp BETWEEN -50 AND 50),
    surface_temp  numeric(4,1) CHECK (surface_temp BETWEEN -50 AND 70),
    water_mm      numeric(3,1) CHECK (water_mm BETWEEN 0 AND 10),
    status        varchar(12)  NOT NULL CHECK (status IN
                     ('черновик', 'завершено', 'утверждено'))
);

-- 8. Измерение --------------------------------------------------------------
CREATE TABLE measurement (
    id            bigserial    PRIMARY KEY,
    inspection_id bigint       NOT NULL REFERENCES inspection (id) ON DELETE CASCADE,
    section_id    bigint       NOT NULL REFERENCES section (id) ON DELETE RESTRICT,
    norm_id       bigint       NOT NULL REFERENCES norm (id) ON DELETE RESTRICT,
    direction     char(1)      NOT NULL CHECK (direction IN ('A', 'B')),
    speed_kmh     smallint     NOT NULL CHECK (speed_kmh > 0),
    friction      numeric(4,3) NOT NULL CHECK (friction BETWEEN 0 AND 1),
    category      varchar(20)  NOT NULL CHECK (category IN
                     ('норма', 'планирование работ', 'недопустимо')),
    CONSTRAINT measurement_uq UNIQUE (inspection_id, section_id, direction)
);

-- 9. Несоответствие ---------------------------------------------------------
CREATE TABLE defect (
    id             bigserial PRIMARY KEY,
    measurement_id bigint    NOT NULL UNIQUE REFERENCES measurement (id) ON DELETE CASCADE,
    kind           varchar(60) NOT NULL,
    level          varchar(16) NOT NULL,
    detected_on    date        NOT NULL,
    status         varchar(12) NOT NULL CHECK (status IN
                     ('открыто', 'в работе', 'устранено', 'отменено'))
);

-- 10. Мероприятие -----------------------------------------------------------
CREATE TABLE work_order (
    id                     bigserial PRIMARY KEY,
    defect_id              bigint    NOT NULL REFERENCES defect (id) ON DELETE RESTRICT,
    employee_id            bigint    NOT NULL REFERENCES employee (id) ON DELETE RESTRICT,
    planned_on             date      NOT NULL,
    done_on                date,
    recheck_measurement_id bigint    REFERENCES measurement (id) ON DELETE SET NULL,
    status                 varchar(12) NOT NULL CHECK (status IN
                             ('назначено', 'выполнено', 'подтверждено', 'отменено')),
    CONSTRAINT work_order_dates_chk CHECK (done_on IS NULL OR done_on >= planned_on),
    CONSTRAINT work_order_done_chk  CHECK (status IN ('назначено', 'отменено')
                                           OR done_on IS NOT NULL)
);

-- Индексы, дополняющие автоматические индексы ключей -----------------------
CREATE INDEX idx_measurement_section ON measurement (section_id, inspection_id DESC);
CREATE INDEX idx_inspection_conducted ON inspection (conducted_at);
CREATE INDEX idx_defect_status ON defect (status) INCLUDE (measurement_id);

-- Функция: участок не выходит за длину элемента ----------------------------
CREATE FUNCTION fn_section_limits() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_len int;
BEGIN
    SELECT length_m INTO v_len FROM element WHERE id = NEW.element_id;
    IF NEW.end_m > v_len THEN
        RAISE EXCEPTION 'Участок выходит за длину элемента: конец % м при длине % м',
              NEW.end_m, v_len USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_section_limits
    BEFORE INSERT OR UPDATE OF element_id, end_m ON section
    FOR EACH ROW EXECUTE FUNCTION fn_section_limits();

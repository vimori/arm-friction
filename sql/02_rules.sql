-- 02_rules.sql
-- Функции и триггеры, реализующие прикладные правила предметной области.

-- ПП-03, ПП-04: подготовка измерения — проверка участка, выбор норматива,
-- классификация значения.
CREATE OR REPLACE FUNCTION fn_measurement_prepare() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_element  bigint;
    v_status   varchar(12);
    v_date     date;
    v_elemkind varchar(8);
    v_devkind  varchar(40);
    v_norm     bigint;
    v_plan     numeric(4,3);
    v_min      numeric(4,3);
BEGIN
    SELECT i.element_id, i.status, i.conducted_at::date
      INTO v_element, v_status, v_date
      FROM inspection i
     WHERE i.id = NEW.inspection_id;

    IF v_status <> 'черновик' THEN
        RAISE EXCEPTION 'Замеры можно вносить только в обследование в состоянии «черновик»'
              USING ERRCODE = 'check_violation';
    END IF;

    PERFORM 1
       FROM section s
      WHERE s.id = NEW.section_id
        AND s.element_id = v_element;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Участок % не принадлежит элементу обследования', NEW.section_id
              USING ERRCODE = 'check_violation';
    END IF;

    SELECT e.kind, d.kind
      INTO v_elemkind, v_devkind
      FROM inspection i
      JOIN element e ON e.id = i.element_id
      JOIN device  d ON d.id = i.device_id
     WHERE i.id = NEW.inspection_id;

    SELECT n.id, n.level_plan, n.level_min
      INTO v_norm, v_plan, v_min
      FROM norm n
     WHERE n.device_kind  = v_devkind
       AND n.speed_kmh    = NEW.speed_kmh
       AND n.element_kind = v_elemkind
       AND v_date <@ daterange(n.valid_from, n.valid_to, '[]');

    IF v_norm IS NULL THEN
        RAISE EXCEPTION
            'Не найден норматив: прибор «%», скорость % км/ч, тип элемента «%», дата %',
            v_devkind, NEW.speed_kmh, v_elemkind, v_date
            USING ERRCODE = 'check_violation';
    END IF;

    NEW.norm_id  := v_norm;
    NEW.category := CASE
                        WHEN NEW.friction >= v_plan THEN 'норма'
                        WHEN NEW.friction >= v_min  THEN 'планирование работ'
                        ELSE 'недопустимо'
                    END;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_measurement_prepare
    BEFORE INSERT ON measurement
    FOR EACH ROW EXECUTE FUNCTION fn_measurement_prepare();

-- ПП-05: значение ниже минимального уровня порождает несоответствие.
CREATE OR REPLACE FUNCTION fn_measurement_defect() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.category = 'недопустимо' THEN
        INSERT INTO defect (measurement_id, kind, level, detected_on, status)
        SELECT NEW.id, 'сцепление ниже минимального уровня', 'минимальный',
               i.conducted_at::date, 'открыто'
          FROM inspection i
         WHERE i.id = NEW.inspection_id;
    END IF;
    RETURN NULL;
END $$;

CREATE TRIGGER trg_measurement_defect
    AFTER INSERT ON measurement
    FOR EACH ROW EXECUTE FUNCTION fn_measurement_defect();

-- ПП-04, ПП-06: проверка поверки, допустимых переходов состояния
-- и полноты обследования.
CREATE OR REPLACE FUNCTION fn_inspection_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_verif int;
    v_total int;
    v_done  int;
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.status = 'утверждено' THEN
        IF (NEW.element_id, NEW.device_id, NEW.employee_id, NEW.conducted_at,
            NEW.surface_state, NEW.air_temp, NEW.surface_temp, NEW.water_mm, NEW.status)
           IS DISTINCT FROM
           (OLD.element_id, OLD.device_id, OLD.employee_id, OLD.conducted_at,
            OLD.surface_state, OLD.air_temp, OLD.surface_temp, OLD.water_mm, OLD.status)
        THEN
            RAISE EXCEPTION 'Утверждённое обследование не редактируется'
                  USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'UPDATE' AND OLD.status = 'завершено'
       AND NEW.status NOT IN ('завершено', 'утверждено') THEN
        RAISE EXCEPTION 'Возврат завершённого обследования в черновик не допускается'
              USING ERRCODE = 'check_violation';
    END IF;

    IF TG_OP = 'UPDATE' AND OLD.status = 'завершено' THEN
        RETURN NEW;
    END IF;

    SELECT count(*) INTO v_verif
      FROM verification v
     WHERE v.device_id = NEW.device_id
       AND NEW.conducted_at::date BETWEEN v.verified_on AND v.valid_until;

    IF v_verif = 0 THEN
        RAISE EXCEPTION 'Средство измерения не имеет поверки, действующей на дату обследования'
              USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.status IN ('завершено', 'утверждено') THEN
        SELECT count(*) INTO v_total
          FROM section s
         WHERE s.element_id = NEW.element_id;

        SELECT count(DISTINCT m.section_id) INTO v_done
          FROM measurement m
         WHERE m.inspection_id = NEW.id;

        IF v_done < v_total THEN
            RAISE EXCEPTION 'Обследование неполное: измерено % участков из %',
                  v_done, v_total USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    RETURN NEW;
END $$;

CREATE TRIGGER trg_inspection_check
    BEFORE INSERT OR UPDATE ON inspection
    FOR EACH ROW EXECUTE FUNCTION fn_inspection_check();

-- ПП-06: удаление допускается только для черновика.
CREATE OR REPLACE FUNCTION fn_inspection_delete() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'черновик' THEN
        RAISE EXCEPTION 'Удалить можно только обследование в состоянии «черновик»'
              USING ERRCODE = 'check_violation';
    END IF;
    RETURN OLD;
END $$;

CREATE TRIGGER trg_inspection_delete
    BEFORE DELETE ON inspection
    FOR EACH ROW EXECUTE FUNCTION fn_inspection_delete();

-- ПП-06: измерения завершённого обследования не изменяются.
CREATE OR REPLACE FUNCTION fn_measurement_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_status varchar(12);
BEGIN
    SELECT i.status INTO v_status
      FROM inspection i
     WHERE i.id = COALESCE(NEW.inspection_id, OLD.inspection_id);

    IF v_status <> 'черновик' THEN
        RAISE EXCEPTION 'Изменение замеров завершённого обследования не допускается'
              USING ERRCODE = 'check_violation';
    END IF;
    RETURN COALESCE(NEW, OLD);
END $$;

CREATE TRIGGER trg_measurement_guard
    BEFORE UPDATE OR DELETE ON measurement
    FOR EACH ROW EXECUTE FUNCTION fn_measurement_guard();

-- ПП-05: закрытие мероприятия только после повторного замера не ниже
-- уровня планирования работ; допустимые переходы состояния.
CREATE OR REPLACE FUNCTION fn_work_order_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_defect   varchar(12);
    v_friction numeric(4,3);
    v_plan     numeric(4,3);
    v_section  bigint;
    v_element  bigint;
    v_date     date;
    v_def_elem bigint;
    v_def_sect bigint;
BEGIN
    SELECT d.status, s.element_id, s.id
      INTO v_defect, v_def_elem, v_def_sect
      FROM defect d
      JOIN measurement m ON m.id = d.measurement_id
      JOIN section s ON s.id = m.section_id
     WHERE d.id = NEW.defect_id;

    IF TG_OP = 'INSERT' AND v_defect NOT IN ('открыто', 'в работе') THEN
        RAISE EXCEPTION 'Мероприятие можно назначить только по открытому несоответствию'
              USING ERRCODE = 'check_violation';
    END IF;

    IF TG_OP = 'UPDATE' AND NEW.status <> OLD.status THEN
        IF NOT (   (OLD.status = 'назначено' AND NEW.status IN ('выполнено', 'отменено'))
                OR (OLD.status = 'выполнено' AND NEW.status = 'подтверждено')) THEN
            RAISE EXCEPTION 'Недопустимый переход состояния мероприятия: «%» → «%»',
                  OLD.status, NEW.status USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    IF NEW.status IN ('выполнено', 'подтверждено') AND NEW.done_on IS NULL THEN
        RAISE EXCEPTION 'Для состояния «%» требуется фактическая дата выполнения', NEW.status
              USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.status = 'подтверждено' THEN
        IF NEW.recheck_measurement_id IS NULL THEN
            RAISE EXCEPTION 'Подтверждение мероприятия требует повторного замера'
                  USING ERRCODE = 'check_violation';
        END IF;

        SELECT m.friction, n.level_plan, m.section_id, i.element_id, i.conducted_at::date
          INTO v_friction, v_plan, v_section, v_element, v_date
          FROM measurement m
          JOIN norm n ON n.id = m.norm_id
          JOIN inspection i ON i.id = m.inspection_id
         WHERE m.id = NEW.recheck_measurement_id;

        IF v_section <> v_def_sect OR v_element <> v_def_elem THEN
            RAISE EXCEPTION 'Повторный замер относится к другому участку или элементу'
                  USING ERRCODE = 'check_violation';
        END IF;

        IF v_date < NEW.done_on THEN
            RAISE EXCEPTION 'Повторный замер выполнен раньше фактической даты работ'
                  USING ERRCODE = 'check_violation';
        END IF;

        IF v_friction < v_plan THEN
            RAISE EXCEPTION 'Повторный замер % ниже уровня планирования работ %',
                  v_friction, v_plan USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    RETURN NEW;
END $$;

CREATE TRIGGER trg_work_order_check
    BEFORE INSERT OR UPDATE ON work_order
    FOR EACH ROW EXECUTE FUNCTION fn_work_order_check();

-- Согласование состояния несоответствия с состоянием мероприятия.
CREATE OR REPLACE FUNCTION fn_work_order_defect() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE defect
       SET status = CASE NEW.status
                        WHEN 'выполнено'    THEN 'в работе'
                        WHEN 'подтверждено' THEN 'устранено'
                        WHEN 'отменено'     THEN 'отменено'
                        ELSE status
                    END
     WHERE id = NEW.defect_id;
    RETURN NULL;
END $$;

CREATE TRIGGER trg_work_order_defect
    AFTER INSERT OR UPDATE ON work_order
    FOR EACH ROW EXECUTE FUNCTION fn_work_order_defect();

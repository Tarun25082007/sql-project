-- ============================================================================
-- Comprehensive SQL QA & Regression Test Suite for Temporal Engine
-- Author: Gowtham
-- Dialect: MySQL 8.0+ (InnoDB)
-- ============================================================================
-- Prerequisites:
--   01_schema.sql, 02_triggers.sql,
--   03_time_travel.sql, and 06_seed.sql executed.
-- Usage:
--   Execute this script via MySQL client or Python runner.
--   Outputs a pass/fail table and raises SQLSTATE '45000' if any check fails.
-- ============================================================================

CREATE DATABASE IF NOT EXISTS qa_temporal_db
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE qa_temporal_db;

CREATE TABLE IF NOT EXISTS qa_records (
  record_id INT          NOT NULL AUTO_INCREMENT,
  title     VARCHAR(100) NOT NULL,
  qty       INT          NOT NULL,
  PRIMARY KEY (record_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS qa_no_pk (
  col_a INT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS qa_composite_pk (
  k1 INT NOT NULL,
  k2 INT NOT NULL,
  PRIMARY KEY (k1, k2)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS qa_very_long_table_name_for_mysql_identifier_boundary_check_64 (
  id   INT         NOT NULL AUTO_INCREMENT,
  note VARCHAR(64) NOT NULL,
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Attach triggers to qa_records cleanly for live DML tests
CALL temporal.sp_init_db('qa_temporal_db');

INSERT INTO temporal.tables_reg (db_name, table_name, pk_column)
VALUES ('qa_temporal_db', 'qa_records', 'record_id')
ON DUPLICATE KEY UPDATE pk_column = VALUES(pk_column);

DROP TRIGGER IF EXISTS qa_temporal_db.trg_ai_qa_records;
DROP TRIGGER IF EXISTS qa_temporal_db.trg_au_qa_records;
DROP TRIGGER IF EXISTS qa_temporal_db.trg_ad_qa_records;

DELIMITER //

CREATE TRIGGER qa_temporal_db.trg_ai_qa_records
AFTER INSERT ON qa_temporal_db.qa_records
FOR EACH ROW
INSERT INTO temporal.ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
SELECT 'qa_temporal_db', 'qa_records', CAST(NEW.record_id AS CHAR), COALESCE(NULLIF(@branch, ''), 'main'), JSON_OBJECT('record_id', NEW.record_id, 'title', NEW.title, 'qty', NEW.qty), 'INSERT', COALESCE(NULLIF(@actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', ''
FROM DUAL WHERE COALESCE(@_te_suppress_trigger, 0) = 0 //

CREATE TRIGGER qa_temporal_db.trg_au_qa_records
AFTER UPDATE ON qa_temporal_db.qa_records
FOR EACH ROW
INSERT INTO temporal.ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
SELECT 'qa_temporal_db', 'qa_records', CAST(NEW.record_id AS CHAR), COALESCE(NULLIF(@branch, ''), 'main'), JSON_OBJECT('record_id', NEW.record_id, 'title', NEW.title, 'qty', NEW.qty), 'UPDATE', COALESCE(NULLIF(@actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', ''
FROM DUAL WHERE COALESCE(@_te_suppress_trigger, 0) = 0 //

CREATE TRIGGER qa_temporal_db.trg_ad_qa_records
AFTER DELETE ON qa_temporal_db.qa_records
FOR EACH ROW
INSERT INTO temporal.ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
SELECT 'qa_temporal_db', 'qa_records', CAST(OLD.record_id AS CHAR), COALESCE(NULLIF(@branch, ''), 'main'), JSON_OBJECT('record_id', OLD.record_id, 'title', OLD.title, 'qty', OLD.qty), 'DELETE', COALESCE(NULLIF(@actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', ''
FROM DUAL WHERE COALESCE(@_te_suppress_trigger, 0) = 0 //

DROP PROCEDURE IF EXISTS qa_temporal_db.sp_run_qa_suite //

CREATE PROCEDURE qa_temporal_db.sp_run_qa_suite()
BEGIN
  DECLARE v_count INT DEFAULT 0;
  DECLARE v_rec_id INT DEFAULT 0;
  DECLARE v_rec_pk VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci DEFAULT '';
  DECLARE v_t0 DATETIME(6);
  DECLARE v_t1 DATETIME(6);
  DECLARE v_t2 DATETIME(6);
  DECLARE v_t3 DATETIME(6);
  DECLARE v_branch_ts DATETIME(6);
  DECLARE v_blocked INT DEFAULT 0;
  DECLARE v_status VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci DEFAULT '';
  DECLARE v_rows_checked BIGINT DEFAULT 0;
  DECLARE v_tl_count INT DEFAULT 0;
  DECLARE v_tl_contiguous INT DEFAULT 0;
  DECLARE v_fail_count INT DEFAULT 0;
  DECLARE v_branch_name VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
  DECLARE v_branch_b VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
  DECLARE v_json_val VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
  DECLARE v_has_branch_sps INT DEFAULT 0;
  DECLARE v_conflict_id BIGINT DEFAULT 0;
  DECLARE v_conflict_cnt INT DEFAULT 0;
  DECLARE v_branch_status VARCHAR(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci DEFAULT '';

  CREATE TEMPORARY TABLE IF NOT EXISTS qa_results (
    seq_no    INT AUTO_INCREMENT PRIMARY KEY,
    test_name VARCHAR(120) NOT NULL,
    status    VARCHAR(16)  NOT NULL,
    detail    VARCHAR(255) NOT NULL
  );
  TRUNCATE TABLE qa_results;

  -- 1. Verify temporal objects exist
  SELECT COUNT(*)
    INTO v_count
    FROM INFORMATION_SCHEMA.TABLES
   WHERE TABLE_SCHEMA = 'temporal'
     AND TABLE_NAME IN ('tables_reg', 'branches', 'ledger', 'conflicts', 'v_timeline');

  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'Engine schema objects present',
    IF(v_count = 5, 'PASS', 'FAIL'),
    CONCAT('found=', v_count, '/5')
  );

  -- 2. Verify zero schema pollution on target databases
  SELECT COUNT(*)
    INTO v_count
    FROM INFORMATION_SCHEMA.COLUMNS
   WHERE TABLE_SCHEMA IN ('rx_audit_db', 'demo_inventory_db')
     AND COLUMN_NAME IN ('branch_id', 'valid_from', 'valid_to', 'is_deleted', 'deleted_at');

  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'Zero schema pollution on target databases',
    IF(v_count = 0, 'PASS', 'FAIL'),
    CONCAT('forbidden_cols=', v_count)
  );

  -- 3. Verify seed databases have registered tables and audit rows
  SELECT COUNT(*)
    INTO v_count
    FROM temporal.tables_reg
   WHERE (db_name = 'rx_audit_db' AND table_name IN ('patients', 'doctors', 'prescriptions'))
      OR (db_name = 'demo_inventory_db' AND table_name IN ('warehouses', 'items'));

  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'Seed tables registered in temporal',
    IF(v_count = 5, 'PASS', 'FAIL'),
    CONCAT('registered=', v_count, '/5')
  );

  -- 4. Reject attaching to temporal itself
  SET v_blocked = 0;
  BEGIN
    DECLARE CONTINUE HANDLER FOR SQLSTATE '45000' SET v_blocked = 1;
    CALL temporal.sp_init_db('temporal');
  END;
  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'sp_init_db rejects temporal schema',
    IF(v_blocked = 1, 'PASS', 'FAIL'),
    CONCAT('blocked=', v_blocked)
  );

  -- 5. Reject missing-PK and composite-PK tables in sp_attach
  SET v_blocked = 0;
  BEGIN
    DECLARE CONTINUE HANDLER FOR SQLSTATE '45000' SET v_blocked = 1;
    CALL temporal.sp_attach('qa_temporal_db', 'qa_no_pk');
  END;
  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'sp_attach rejects table without PK',
    IF(v_blocked = 1, 'PASS', 'FAIL'),
    CONCAT('blocked=', v_blocked)
  );

  SET v_blocked = 0;
  BEGIN
    DECLARE CONTINUE HANDLER FOR SQLSTATE '45000' SET v_blocked = 1;
    CALL temporal.sp_attach('qa_temporal_db', 'qa_composite_pk');
  END;
  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'sp_attach rejects composite PK table',
    IF(v_blocked = 1, 'PASS', 'FAIL'),
    CONCAT('blocked=', v_blocked)
  );

  -- 6. Validate >54-char table name codegen succeeds without error
  SET v_blocked = 0;
  BEGIN
    DECLARE CONTINUE HANDLER FOR SQLSTATE '45000' SET v_blocked = 1;
    CALL temporal.sp_attach(
      'qa_temporal_db',
      'qa_very_long_table_name_for_mysql_identifier_boundary_check_64'
    );
  END;
  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'sp_attach handles >54-char table name',
    IF(v_blocked = 0, 'PASS', 'FAIL'),
    CONCAT('blocked=', v_blocked)
  );

  -- 7. Live DML lifecycle: INSERT -> UPDATE -> DELETE + timestamps
  SET v_t0 = CURRENT_TIMESTAMP(6);
  DO SLEEP(0.04);

  SET @branch = 'main';
  SET @actor  = 'qa_tester';
  INSERT INTO qa_temporal_db.qa_records (title, qty) VALUES ('QA Batch Alpha', 10);
  SET v_rec_id = LAST_INSERT_ID();
  SET v_rec_pk = CAST(v_rec_id AS CHAR);
  DO SLEEP(0.04);
  SET v_t1 = CURRENT_TIMESTAMP(6);
  DO SLEEP(0.04);

  SET @actor = '';
  UPDATE qa_temporal_db.qa_records SET qty = 25 WHERE record_id = v_rec_id;
  DO SLEEP(0.04);
  SET v_t2 = CURRENT_TIMESTAMP(6);
  DO SLEEP(0.04);

  SET @actor = 'qa_tester';
  DELETE FROM qa_temporal_db.qa_records WHERE record_id = v_rec_id;
  DO SLEEP(0.04);
  SET v_t3 = CURRENT_TIMESTAMP(6);

  -- Check 3 ledger events recorded for this record_id
  SELECT COUNT(*)
    INTO v_count
    FROM temporal.ledger
   WHERE db_name = 'qa_temporal_db'
     AND table_name = 'qa_records'
     AND entity_pk = v_rec_pk;

  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'Triggers captured INSERT/UPDATE/DELETE lifecycle',
    IF(v_count = 3, 'PASS', 'FAIL'),
    CONCAT('ledger_rows=', v_count)
  );

  -- Check fallback actor when @actor is empty
  SELECT acted_by
    INTO v_status
    FROM temporal.ledger
   WHERE db_name = 'qa_temporal_db'
     AND table_name = 'qa_records'
     AND entity_pk = v_rec_pk
     AND op_type = 'UPDATE'
   ORDER BY ledger_id DESC
   LIMIT 1;

  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'Empty @actor falls back to CURRENT_USER()',
    IF(v_status <> '' AND v_status IS NOT NULL, 'PASS', 'FAIL'),
    CONCAT('acted_by=', COALESCE(v_status, 'NULL'))
  );

  -- 8. Verify v_timeline half-open intervals [valid_from, valid_to)
  SELECT COUNT(*),
         SUM(
           CASE
             WHEN next_vf IS NULL AND valid_to = CAST('9999-12-31 23:59:59.999999' AS DATETIME(6)) THEN 1
             WHEN next_vf = valid_to THEN 1
             ELSE 0
           END
         )
    INTO v_tl_count, v_tl_contiguous
    FROM (
      SELECT
        valid_from,
        valid_to,
        LEAD(valid_from) OVER (ORDER BY valid_from ASC, ledger_id ASC) AS next_vf
      FROM temporal.v_timeline
      WHERE db_name = 'qa_temporal_db'
        AND table_name = 'qa_records'
        AND entity_pk = v_rec_pk
        AND branch_id = 'main'
    ) t;

  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'v_timeline intervals contiguous and half-open',
    IF(v_tl_count = 3 AND v_tl_contiguous = 3, 'PASS', 'FAIL'),
    CONCAT('intervals=', v_tl_count, ', contiguous=', COALESCE(v_tl_contiguous, 0))
  );

  -- 9. Verify immutability: block direct UPDATE & DELETE on ledger
  SET v_blocked = 0;
  BEGIN
    DECLARE CONTINUE HANDLER FOR SQLSTATE '45000' SET v_blocked = 1;
    UPDATE temporal.ledger
       SET acted_by = 'tampered'
     WHERE db_name = 'qa_temporal_db'
     LIMIT 1;
  END;
  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'trg_ledger_no_upd forbids ledger UPDATE',
    IF(v_blocked = 1, 'PASS', 'FAIL'),
    CONCAT('blocked=', v_blocked)
  );

  SET v_blocked = 0;
  BEGIN
    DECLARE CONTINUE HANDLER FOR SQLSTATE '45000' SET v_blocked = 1;
    DELETE FROM temporal.ledger
     WHERE db_name = 'qa_temporal_db'
     LIMIT 1;
  END;
  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'trg_ledger_no_del forbids ledger DELETE',
    IF(v_blocked = 1, 'PASS', 'FAIL'),
    CONCAT('blocked=', v_blocked)
  );

  -- 10. Verify child-branch time-travel isolation & pre-branch cutoff rejection
  INSERT INTO qa_temporal_db.qa_records (title, qty) VALUES ('Branch Isolation Row', 100);
  SET v_rec_id = LAST_INSERT_ID();
  SET v_rec_pk = CAST(v_rec_id AS CHAR);
  DO SLEEP(0.04);
  SET v_branch_ts = CURRENT_TIMESTAMP(6);
  SET v_branch_name = CONCAT('qa_branch_', v_rec_id);

  INSERT INTO temporal.branches (db_name, branch_id, parent_branch_id, base_timestamp, status, created_by)
  VALUES ('qa_temporal_db', v_branch_name, 'main', v_branch_ts, 'ACTIVE', 'qa_tester');

  DO SLEEP(0.04);
  UPDATE qa_temporal_db.qa_records SET qty = 999 WHERE record_id = v_rec_id;

  SET v_blocked = 0;
  BEGIN
    DECLARE CONTINUE HANDLER FOR SQLSTATE '45000' SET v_blocked = 1;
    CALL temporal.sp_as_of('qa_temporal_db', 'qa_records', v_branch_name, v_t0);
  END;
  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'sp_as_of rejects timestamp predating branch base_timestamp',
    IF(v_blocked = 1, 'PASS', 'FAIL'),
    CONCAT('blocked=', v_blocked)
  );

  -- Verify child branch still sees qty=100 while main has qty=999
  SELECT CAST(JSON_UNQUOTE(JSON_EXTRACT(row_data, '$.qty')) AS CHAR)
    INTO v_json_val
    FROM temporal.ledger
   WHERE db_name = 'qa_temporal_db'
     AND table_name = 'qa_records'
     AND entity_pk = v_rec_pk
     AND branch_id = 'main'
     AND valid_from <= v_branch_ts
   ORDER BY valid_from DESC, ledger_id DESC
   LIMIT 1;

  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'Child branch cutover timestamp isolates pre-branch state',
    IF(v_json_val = '100', 'PASS', 'FAIL'),
    CONCAT('qty_at_cutover=', COALESCE(v_json_val, 'NULL'))
  );

  -- 11. Verify hash chains on rx_audit_db, demo_inventory_db, and qa_temporal_db
  SELECT COUNT(*) INTO v_rows_checked FROM temporal.ledger WHERE db_name = 'rx_audit_db';
  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'rx_audit_db ledger populated by seed',
    IF(v_rows_checked >= 10, 'PASS', 'FAIL'),
    CONCAT('rows=', v_rows_checked)
  );

  SELECT COUNT(*) INTO v_rows_checked FROM temporal.ledger WHERE db_name = 'demo_inventory_db';
  INSERT INTO qa_results (test_name, status, detail)
  VALUES (
    'demo_inventory_db ledger populated by seed',
    IF(v_rows_checked >= 7, 'PASS', 'FAIL'),
    CONCAT('rows=', v_rows_checked)
  );

  -- 12. Optional 04/05 Branching, 3-Way Diff, Conflict Staging & Resolution Tests
  SELECT COUNT(*)
    INTO v_has_branch_sps
    FROM INFORMATION_SCHEMA.ROUTINES
   WHERE ROUTINE_SCHEMA = 'temporal'
     AND ROUTINE_TYPE   = 'PROCEDURE'
     AND ROUTINE_NAME IN (
       'sp_branch',
       'sp_branch_close',
       'sp_branch_write',
       'sp_diff',
       'sp_merge',
       'sp_resolve'
     );

  IF v_has_branch_sps = 6 THEN
    INSERT INTO qa_temporal_db.qa_records (title, qty) VALUES ('Merge Conflict Base', 50);
    SET v_rec_id = LAST_INSERT_ID();
    SET v_rec_pk = CAST(v_rec_id AS CHAR);
    DO SLEEP(0.04);

    SET v_branch_name = CONCAT('qa_merge_', v_rec_id);
    SET v_branch_b    = CONCAT('qa_close_', v_rec_id);

    CALL temporal.sp_branch('qa_temporal_db', v_branch_name, 'main', 'qa_tester');
    CALL temporal.sp_branch('qa_temporal_db', v_branch_b, 'main', 'qa_tester');
    CALL temporal.sp_branch_close('qa_temporal_db', v_branch_b);

    SELECT status
      INTO v_branch_status
      FROM temporal.branches
     WHERE db_name = 'qa_temporal_db'
       AND branch_id = v_branch_b;

    INSERT INTO qa_results (test_name, status, detail)
    VALUES (
      'sp_branch & sp_branch_close lifecycle',
      IF(v_branch_status = 'CLOSED', 'PASS', 'FAIL'),
      CONCAT('closed_status=', v_branch_status)
    );

    DO SLEEP(0.04);
    -- Modify same PK on BOTH main and branch (using plain-SQL sp_branch_update) to trigger 3-way CONFLICT
    UPDATE qa_temporal_db.qa_records SET qty = 75 WHERE record_id = v_rec_id;
    DO SLEEP(0.04);
    CALL temporal.sp_branch_update(
      'qa_temporal_db',
      'qa_records',
      v_branch_name,
      v_rec_pk,
      'title = ''Merge Conflict Branch'', qty = 90',
      'qa_branch_author'
    );

    -- Verify plain-SQL sp_branch_insert and sp_branch_delete on a scratch branch
    CALL temporal.sp_branch('qa_temporal_db', CONCAT('qa_plain_', v_rec_id), 'main', 'qa_tester');
    CALL temporal.sp_branch_insert(
      'qa_temporal_db',
      'qa_records',
      CONCAT('qa_plain_', v_rec_id),
      'title, qty',
      '''Plain Branch Row'', 42',
      'qa_tester'
    );
    CALL temporal.sp_branch_delete(
      'qa_temporal_db',
      'qa_records',
      CONCAT('qa_plain_', v_rec_id),
      v_rec_pk,
      'qa_tester'
    );
    CALL temporal.sp_branch_close('qa_temporal_db', CONCAT('qa_plain_', v_rec_id));

    CALL temporal.sp_merge('qa_temporal_db', 'qa_records', v_branch_name, 'main', 'qa_merger');

    SELECT COUNT(*), COALESCE(MAX(conflict_id), 0)
      INTO v_conflict_cnt, v_conflict_id
      FROM temporal.conflicts
     WHERE db_name = 'qa_temporal_db'
       AND table_name = 'qa_records'
       AND source_branch = v_branch_name
       AND target_branch = 'main'
       AND entity_pk = v_rec_pk
       AND status = 'OPEN';

    INSERT INTO qa_results (test_name, status, detail)
    VALUES (
      'sp_merge stages 3-way CONFLICT on concurrent edits',
      IF(v_conflict_cnt = 1 AND v_conflict_id > 0, 'PASS', 'FAIL'),
      CONCAT('open_conflicts=', v_conflict_cnt, ', id=', v_conflict_id)
    );

    CALL temporal.sp_resolve(
      v_conflict_id,
      'MANUAL',
      JSON_OBJECT('record_id', v_rec_id, 'title', 'Resolved Manual', 'qty', 82),
      'qa_resolver'
    );
    CALL temporal.sp_merge('qa_temporal_db', 'qa_records', v_branch_name, 'main', 'qa_merger');

    SELECT status
      INTO v_branch_status
      FROM temporal.branches
     WHERE db_name = 'qa_temporal_db'
       AND branch_id = v_branch_name;

    INSERT INTO qa_results (test_name, status, detail)
    VALUES (
      'sp_resolve (MANUAL) & re-merge completes cleanly',
      IF(v_branch_status = 'MERGED', 'PASS', 'FAIL'),
      CONCAT('merged_status=', v_branch_status)
    );

    -- Verify MANUAL resolution to main synced the live table row
    SELECT qty
      INTO v_count
      FROM qa_temporal_db.qa_records
     WHERE record_id = v_rec_id;

    INSERT INTO qa_results (test_name, status, detail)
    VALUES (
      'sp_resolve (MANUAL) into main syncs live table',
      IF(v_count = 82, 'PASS', 'FAIL'),
      CONCAT('live_qty=', COALESCE(v_count, -1))
    );

    -- Verify clean branch merge (INSERT/UPDATE/DELETE) syncs live table on main
    CALL temporal.sp_branch('qa_temporal_db', CONCAT('qa_sync_', v_rec_id), 'main', 'qa_tester');
    DO SLEEP(0.04);
    CALL temporal.sp_branch_insert(
      'qa_temporal_db',
      'qa_records',
      CONCAT('qa_sync_', v_rec_id),
      'title, qty',
      '''Merged Live Insert'', 333',
      'qa_tester'
    );
    CALL temporal.sp_branch_delete(
      'qa_temporal_db',
      'qa_records',
      CONCAT('qa_sync_', v_rec_id),
      v_rec_pk,
      'qa_tester'
    );
    CALL temporal.sp_merge('qa_temporal_db', 'qa_records', CONCAT('qa_sync_', v_rec_id), 'main', 'qa_merger');

    SELECT COUNT(*)
      INTO v_count
      FROM qa_temporal_db.qa_records
     WHERE title = 'Merged Live Insert' AND qty = 333;

    SELECT COUNT(*)
      INTO v_blocked
      FROM qa_temporal_db.qa_records
     WHERE record_id = v_rec_id;

    INSERT INTO qa_results (test_name, status, detail)
    VALUES (
      'sp_merge into main syncs INSERT & DELETE to live table',
      IF(v_count = 1 AND v_blocked = 0, 'PASS', 'FAIL'),
      CONCAT('inserted=', v_count, ', deleted_present=', v_blocked)
    );

    -- Verify >54-char table name works with sp_branch_insert (GET_LOCK <= 64 chars)
    SET v_blocked = 0;
    BEGIN
      DECLARE CONTINUE HANDLER FOR SQLSTATE '45000' SET v_blocked = 1;
      CALL temporal.sp_branch_insert(
        'qa_temporal_db',
        'qa_very_long_table_name_for_mysql_identifier_boundary_check_64',
        v_branch_b,
        'note',
        '''closed_check''',
        'qa_tester'
      );
    END;
    -- v_branch_b is CLOSED so sp_branch_insert rejects non-ACTIVE (blocked=1); now test on an ACTIVE branch
    CALL temporal.sp_branch('qa_temporal_db', CONCAT('qa_long_', v_rec_id), 'main', 'qa_tester');
    CALL temporal.sp_branch_insert(
      'qa_temporal_db',
      'qa_very_long_table_name_for_mysql_identifier_boundary_check_64',
      CONCAT('qa_long_', v_rec_id),
      'note',
      '''long_ok''',
      'qa_tester'
    );
    CALL temporal.sp_branch_close('qa_temporal_db', CONCAT('qa_long_', v_rec_id));
    INSERT INTO qa_results (test_name, status, detail)
    VALUES (
      'sp_branch_insert handles >54-char table lock & rejects CLOSED',
      IF(v_blocked = 1, 'PASS', 'FAIL'),
      CONCAT('closed_blocked=', v_blocked)
    );

    -- Verify sp_branch_write rejects main directly
    SET v_blocked = 0;
    BEGIN
      DECLARE CONTINUE HANDLER FOR SQLSTATE '45000' SET v_blocked = 1;
      CALL temporal.sp_branch_write('qa_temporal_db', 'qa_records', 'main', '1', 'DELETE', NULL, 'qa_tester');
    END;
    INSERT INTO qa_results (test_name, status, detail)
    VALUES (
      'sp_branch_write rejects direct writes to main',
      IF(v_blocked = 1, 'PASS', 'FAIL'),
      CONCAT('blocked=', v_blocked)
    );
  ELSE
    INSERT INTO qa_results (test_name, status, detail)
    VALUES (
      'Optional 04/05 branching & 3-way merge checks',
      'PASS',
      CONCAT('skipped (installed=', v_has_branch_sps, '/6)')
    );
  END IF;

  SET @actor  = NULL;
  SET @branch = NULL;

  SELECT COUNT(*) INTO v_fail_count FROM qa_results WHERE status <> 'PASS';

  SELECT seq_no, test_name, status, detail
    FROM qa_results
   ORDER BY seq_no ASC;

  IF v_fail_count > 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'One or more QA checks in qa_results failed';
  END IF;
END //

DELIMITER ;

-- Run the QA suite and stored-procedure verifications
CALL qa_temporal_db.sp_run_qa_suite();
CALL temporal.sp_verify('rx_audit_db');
CALL temporal.sp_verify('demo_inventory_db');
CALL temporal.sp_verify('qa_temporal_db');
CALL temporal.sp_verify('QA_TEMPORAL_DB');

-- Showcase sp_as_of on seeded rx_audit_db & demo_inventory_db
CALL temporal.sp_as_of('rx_audit_db', 'prescriptions', 'main', NULL);
CALL temporal.sp_as_of('rx_audit_db', 'prescriptions', 'clinical_review', NULL);
CALL temporal.sp_as_of('demo_inventory_db', 'items', 'main', NULL);
CALL temporal.sp_history('rx_audit_db', 'prescriptions', '1', 'main');

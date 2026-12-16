-- ============================================================================
-- Temporal Engine: Attachment & Time-Travel Procedures
-- Target: temporal (MySQL 8.0+ InnoDB)
-- ============================================================================

USE temporal;

DROP PROCEDURE IF EXISTS sp_init_db;
DROP PROCEDURE IF EXISTS sp_attach;
DROP PROCEDURE IF EXISTS sp_as_of;
DROP PROCEDURE IF EXISTS sp_history;

DELIMITER //

-- ----------------------------------------------------------------------------
-- 1. sp_init_db: validate target schema and seed root 'main' branch
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_init_db(
  IN p_db_name VARCHAR(64)
)
BEGIN
  DECLARE v_schema_exists INT DEFAULT 0;

  IF LOWER(p_db_name) IN ('temporal', 'mysql', 'information_schema', 'performance_schema', 'sys') THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot attach temporal to system or engine schemas';
  END IF;

  SELECT COUNT(*)
    INTO v_schema_exists
    FROM INFORMATION_SCHEMA.SCHEMATA
   WHERE SCHEMA_NAME = p_db_name;

  IF v_schema_exists = 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target database does not exist in INFORMATION_SCHEMA.SCHEMATA';
  END IF;

  INSERT IGNORE INTO branches (
    db_name,
    branch_id,
    parent_branch_id,
    base_timestamp,
    status,
    created_by
  ) VALUES (
    p_db_name,
    'main',
    NULL,
    '1970-01-01 00:00:00.000000',
    'ACTIVE',
    CURRENT_USER()
  );
END //

-- ----------------------------------------------------------------------------
-- 2. sp_attach: register table and emit trigger DDL statements
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_attach(
  IN p_db_name    VARCHAR(64),
  IN p_table_name VARCHAR(64)
)
BEGIN
  DECLARE v_table_exists INT DEFAULT 0;
  DECLARE v_pk_count INT DEFAULT 0;
  DECLARE v_pk_col VARCHAR(64) DEFAULT NULL;
  DECLARE v_new_json_args LONGTEXT;
  DECLARE v_old_json_args LONGTEXT;
  DECLARE v_safe_db VARCHAR(128);
  DECLARE v_safe_tbl VARCHAR(128);
  DECLARE v_safe_pk VARCHAR(128);
  DECLARE v_trg_suffix VARCHAR(64);
  DECLARE v_trg_ai VARCHAR(128);
  DECLARE v_trg_au VARCHAR(128);
  DECLARE v_trg_ad VARCHAR(128);
  DECLARE v_db_lit VARCHAR(130);
  DECLARE v_tbl_lit VARCHAR(130);

  SET SESSION group_concat_max_len = 1000000;

  CALL sp_init_db(p_db_name);

  SELECT COUNT(*)
    INTO v_table_exists
    FROM INFORMATION_SCHEMA.TABLES
   WHERE TABLE_SCHEMA = p_db_name
     AND TABLE_NAME = p_table_name
     AND TABLE_TYPE = 'BASE TABLE';

  IF v_table_exists = 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target base table does not exist in target database';
  END IF;

  SELECT COUNT(*), MAX(COLUMN_NAME)
    INTO v_pk_count, v_pk_col
    FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE
   WHERE TABLE_SCHEMA = p_db_name
     AND TABLE_NAME = p_table_name
     AND CONSTRAINT_NAME = 'PRIMARY';

  IF v_pk_count <> 1 OR v_pk_col IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Table must have exactly ONE primary key column (composite or missing PKs are unsupported)';
  END IF;

  INSERT INTO tables_reg (db_name, table_name, pk_column)
  VALUES (p_db_name, p_table_name, v_pk_col)
  ON DUPLICATE KEY UPDATE
    pk_column = VALUES(pk_column);

  SELECT
    GROUP_CONCAT(
      CONCAT('\'', REPLACE(REPLACE(COLUMN_NAME, '\\', '\\\\'), '\'', '\'\''), '\', NEW.`', REPLACE(COLUMN_NAME, '`', '``'), '`')
      ORDER BY ORDINAL_POSITION ASC
      SEPARATOR ', '
    ),
    GROUP_CONCAT(
      CONCAT('\'', REPLACE(REPLACE(COLUMN_NAME, '\\', '\\\\'), '\'', '\'\''), '\', OLD.`', REPLACE(COLUMN_NAME, '`', '``'), '`')
      ORDER BY ORDINAL_POSITION ASC
      SEPARATOR ', '
    )
    INTO v_new_json_args, v_old_json_args
    FROM INFORMATION_SCHEMA.COLUMNS
   WHERE TABLE_SCHEMA = p_db_name
     AND TABLE_NAME = p_table_name;

  SET v_safe_db  = CONCAT('`', REPLACE(p_db_name, '`', '``'), '`');
  SET v_safe_tbl = CONCAT('`', REPLACE(p_table_name, '`', '``'), '`');
  SET v_safe_pk  = CONCAT('`', REPLACE(v_pk_col, '`', '``'), '`');
  SET v_db_lit   = CONCAT('\'', REPLACE(REPLACE(p_db_name, '\\', '\\\\'), '\'', '\'\''), '\'');
  SET v_tbl_lit  = CONCAT('\'', REPLACE(REPLACE(p_table_name, '\\', '\\\\'), '\'', '\'\''), '\'');

  IF CHAR_LENGTH(p_table_name) <= 54 THEN
    SET v_trg_suffix = p_table_name;
  ELSE
    SET v_trg_suffix = CONCAT(LEFT(p_table_name, 45), '_', LEFT(MD5(p_table_name), 8));
  END IF;

  SET v_trg_ai = CONCAT('`', REPLACE(CONCAT('trg_ai_', v_trg_suffix), '`', '``'), '`');
  SET v_trg_au = CONCAT('`', REPLACE(CONCAT('trg_au_', v_trg_suffix), '`', '``'), '`');
  SET v_trg_ad = CONCAT('`', REPLACE(CONCAT('trg_ad_', v_trg_suffix), '`', '``'), '`');

  SELECT 1 AS step_order,
         CONCAT('DROP TRIGGER IF EXISTS ', v_safe_db, '.', v_trg_ai) AS sql_statement
  UNION ALL
  SELECT 2 AS step_order,
         CONCAT(
           'CREATE TRIGGER ', v_safe_db, '.', v_trg_ai,
           ' AFTER INSERT ON ', v_safe_db, '.', v_safe_tbl,
           ' FOR EACH ROW ',
           'INSERT INTO temporal.ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash) ',
           'SELECT ', v_db_lit, ', ', v_tbl_lit, ', CAST(NEW.', v_safe_pk, ' AS CHAR), COALESCE(NULLIF(@branch, ''''), ''main''), JSON_OBJECT(', v_new_json_args, '), ''INSERT'', COALESCE(NULLIF(@actor, ''''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '''', '''' ',
           'FROM DUAL WHERE COALESCE(@_te_suppress_trigger, 0) = 0'
         ) AS sql_statement
  UNION ALL
  SELECT 3 AS step_order,
         CONCAT('DROP TRIGGER IF EXISTS ', v_safe_db, '.', v_trg_au) AS sql_statement
  UNION ALL
  SELECT 4 AS step_order,
         CONCAT(
           'CREATE TRIGGER ', v_safe_db, '.', v_trg_au,
           ' AFTER UPDATE ON ', v_safe_db, '.', v_safe_tbl,
           ' FOR EACH ROW ',
           'INSERT INTO temporal.ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash) ',
           'SELECT ', v_db_lit, ', ', v_tbl_lit, ', CAST(NEW.', v_safe_pk, ' AS CHAR), COALESCE(NULLIF(@branch, ''''), ''main''), JSON_OBJECT(', v_new_json_args, '), ''UPDATE'', COALESCE(NULLIF(@actor, ''''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '''', '''' ',
           'FROM DUAL WHERE COALESCE(@_te_suppress_trigger, 0) = 0'
         ) AS sql_statement
  UNION ALL
  SELECT 5 AS step_order,
         CONCAT('DROP TRIGGER IF EXISTS ', v_safe_db, '.', v_trg_ad) AS sql_statement
  UNION ALL
  SELECT 6 AS step_order,
         CONCAT(
           'CREATE TRIGGER ', v_safe_db, '.', v_trg_ad,
           ' AFTER DELETE ON ', v_safe_db, '.', v_safe_tbl,
           ' FOR EACH ROW ',
           'INSERT INTO temporal.ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash) ',
           'SELECT ', v_db_lit, ', ', v_tbl_lit, ', CAST(OLD.', v_safe_pk, ' AS CHAR), COALESCE(NULLIF(@branch, ''''), ''main''), JSON_OBJECT(', v_old_json_args, '), ''DELETE'', COALESCE(NULLIF(@actor, ''''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '''', '''' ',
           'FROM DUAL WHERE COALESCE(@_te_suppress_trigger, 0) = 0'
         ) AS sql_statement
  ORDER BY step_order ASC;
END //

-- ----------------------------------------------------------------------------
-- 3. sp_as_of: point-in-time query returning real table columns + metadata
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_as_of(
  IN p_db_name    VARCHAR(64),
  IN p_table_name VARCHAR(64),
  IN p_branch_id  VARCHAR(64),
  IN p_target_ts  DATETIME(6)
)
BEGIN
  DECLARE v_exists INT DEFAULT 0;
  DECLARE v_parent_branch_id VARCHAR(64) DEFAULT NULL;
  DECLARE v_base_timestamp DATETIME(6) DEFAULT NULL;
  DECLARE v_jt_cols LONGTEXT DEFAULT NULL;
  DECLARE v_pk_col VARCHAR(64) DEFAULT NULL;
  DECLARE v_order_expr VARCHAR(256);

  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    SET @_te_as_of_sql = NULL;
    DROP TEMPORARY TABLE IF EXISTS tmp_as_of_rows;
    RESIGNAL;
  END;

  SET SESSION group_concat_max_len = 1000000;

  SELECT COUNT(*)
    INTO v_exists
    FROM branches
   WHERE db_name = p_db_name
     AND branch_id = p_branch_id;

  IF v_exists = 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Branch does not exist for target database';
  END IF;

  IF p_target_ts IS NULL THEN
    SET p_target_ts = CURRENT_TIMESTAMP(6);
  END IF;

  SELECT parent_branch_id, base_timestamp
    INTO v_parent_branch_id, v_base_timestamp
    FROM branches
   WHERE db_name = p_db_name
     AND branch_id = p_branch_id;

  IF v_parent_branch_id IS NOT NULL AND p_target_ts < v_base_timestamp THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target timestamp predates branch base_timestamp';
  END IF;

  SELECT
    GROUP_CONCAT(
      CONCAT(
        '`', REPLACE(COLUMN_NAME, '`', '``'), '` ',
        COLUMN_TYPE,
        ' PATH ''$."', REPLACE(REPLACE(REPLACE(COLUMN_NAME, '\\', '\\\\\\\\'), '"', '\\\\"'), '\'', '\'\''), '"'' NULL ON EMPTY NULL ON ERROR'
      )
      ORDER BY ORDINAL_POSITION ASC
      SEPARATOR ', '
    )
    INTO v_jt_cols
    FROM INFORMATION_SCHEMA.COLUMNS
   WHERE TABLE_SCHEMA = p_db_name
     AND TABLE_NAME = p_table_name;

  IF v_jt_cols IS NULL OR v_jt_cols = '' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target table does not exist in INFORMATION_SCHEMA.COLUMNS';
  END IF;

  SELECT MAX(pk_column)
    INTO v_pk_col
    FROM tables_reg
   WHERE db_name = p_db_name
     AND table_name = p_table_name;

  IF v_pk_col IS NOT NULL THEN
    SET v_order_expr = CONCAT('jt.`', REPLACE(v_pk_col, '`', '``'), '` ASC');
  ELSE
    SET v_order_expr = 't.entity_pk ASC';
  END IF;

  DROP TEMPORARY TABLE IF EXISTS tmp_as_of_rows;
  CREATE TEMPORARY TABLE tmp_as_of_rows (
    entity_pk     VARCHAR(128) NOT NULL,
    source_branch VARCHAR(64)  NOT NULL,
    row_data      JSON         NOT NULL,
    op_type       VARCHAR(16)  NOT NULL,
    acted_by      VARCHAR(120) NOT NULL,
    valid_from    DATETIME(6)  NOT NULL
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

  INSERT INTO tmp_as_of_rows (entity_pk, source_branch, row_data, op_type, acted_by, valid_from)
  WITH RECURSIVE branch_lineage AS (
    SELECT
      b.db_name,
      b.branch_id,
      b.parent_branch_id,
      b.base_timestamp,
      0 AS depth,
      p_target_ts AS effective_cutoff
    FROM branches b
    WHERE b.db_name = p_db_name
      AND b.branch_id = p_branch_id

    UNION ALL

    SELECT
      p.db_name,
      p.branch_id,
      p.parent_branch_id,
      p.base_timestamp,
      bl.depth + 1 AS depth,
      LEAST(bl.effective_cutoff, bl.base_timestamp) AS effective_cutoff
    FROM branches p
    INNER JOIN branch_lineage bl
      ON p.db_name = bl.db_name
     AND p.branch_id = bl.parent_branch_id
  ),
  ranked_ledger AS (
    SELECT
      al.entity_pk,
      al.branch_id AS source_branch,
      al.row_data,
      al.op_type,
      al.acted_by,
      al.valid_from,
      ROW_NUMBER() OVER (
        PARTITION BY al.entity_pk
        ORDER BY bl.depth ASC, al.valid_from DESC, al.ledger_id DESC
      ) AS rn
    FROM ledger al
    INNER JOIN branch_lineage bl
      ON al.db_name = bl.db_name
     AND al.branch_id = bl.branch_id
    WHERE al.db_name = p_db_name
      AND al.table_name = p_table_name
      AND al.valid_from <= bl.effective_cutoff
  )
  SELECT
    entity_pk,
    source_branch,
    row_data,
    op_type,
    acted_by,
    valid_from
  FROM ranked_ledger
  WHERE rn = 1
    AND op_type <> 'DELETE';

  SET @_te_as_of_sql = CONCAT(
    'SELECT jt.*, t.source_branch AS _branch, t.op_type AS _op, t.acted_by AS _actor, t.valid_from AS _valid_from ',
    'FROM tmp_as_of_rows t ',
    'JOIN JSON_TABLE(t.row_data, ''$'' COLUMNS (', v_jt_cols, ')) jt ON TRUE ',
    'ORDER BY ', v_order_expr
  );

  PREPARE stmt_as_of FROM @_te_as_of_sql;
  SET @_te_as_of_sql = NULL;
  EXECUTE stmt_as_of;
  DEALLOCATE PREPARE stmt_as_of;

  DROP TEMPORARY TABLE IF EXISTS tmp_as_of_rows;
END //

-- ----------------------------------------------------------------------------
-- 4. sp_history: full valid-time history for a single entity
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_history(
  IN p_db_name    VARCHAR(64),
  IN p_table_name VARCHAR(64),
  IN p_entity_pk  VARCHAR(128),
  IN p_branch_id  VARCHAR(64)
)
BEGIN
  SELECT
    ledger_id,
    db_name,
    table_name,
    entity_pk,
    branch_id,
    row_data,
    op_type,
    acted_by,
    valid_from,
    valid_to,
    prev_row_hash,
    row_hash
  FROM v_timeline
  WHERE db_name = p_db_name
    AND table_name = p_table_name
    AND entity_pk = p_entity_pk
    AND branch_id = p_branch_id
  ORDER BY valid_from ASC, ledger_id ASC;
END //

DELIMITER ;

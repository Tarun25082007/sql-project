-- ============================================================================
-- Temporal Engine: Branch Management Procedures
-- Target: temporal (MySQL 8.0+ InnoDB)
-- ============================================================================

USE temporal;

DROP PROCEDURE IF EXISTS sp_branch;
DROP PROCEDURE IF EXISTS sp_branches;
DROP PROCEDURE IF EXISTS sp_branch_get;
DROP PROCEDURE IF EXISTS sp_branch_close;
DROP PROCEDURE IF EXISTS sp_branch_write;
DROP PROCEDURE IF EXISTS sp_branch_insert;
DROP PROCEDURE IF EXISTS sp_branch_update;
DROP PROCEDURE IF EXISTS sp_branch_delete;

DELIMITER //

-- ----------------------------------------------------------------------------
-- 1. sp_branch: create a lightweight branch off an active parent branch
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_branch(
  IN p_db_name          VARCHAR(64),
  IN p_branch_id        VARCHAR(64),
  IN p_parent_branch_id VARCHAR(64),
  IN p_created_by       VARCHAR(120)
)
BEGIN
  DECLARE v_db_name VARCHAR(64);
  DECLARE v_branch_id VARCHAR(64);
  DECLARE v_parent VARCHAR(64);
  DECLARE v_parent_status VARCHAR(16) DEFAULT NULL;
  DECLARE v_exists INT DEFAULT 0;
  DECLARE v_actor VARCHAR(120);

  SET v_db_name = TRIM(COALESCE(p_db_name, ''));
  SET v_branch_id = TRIM(COALESCE(p_branch_id, ''));

  IF v_db_name = '' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'p_db_name is required';
  END IF;

  IF v_branch_id = '' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'p_branch_id is required';
  END IF;

  IF v_branch_id = 'main' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot manually create reserved branch name main';
  END IF;

  SET v_parent = COALESCE(NULLIF(TRIM(p_parent_branch_id), ''), 'main');

  SELECT status
    INTO v_parent_status
    FROM branches
   WHERE db_name = v_db_name
     AND branch_id = v_parent;

  IF v_parent_status IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Parent branch does not exist for target database';
  END IF;

  IF v_parent_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot branch from a non-ACTIVE parent branch';
  END IF;

  SELECT COUNT(*)
    INTO v_exists
    FROM branches
   WHERE db_name = v_db_name
     AND branch_id = v_branch_id;

  IF v_exists > 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Branch already exists for target database';
  END IF;

  SET v_actor = COALESCE(
    NULLIF(TRIM(p_created_by), ''),
    NULLIF(@actor, ''),
    CURRENT_USER()
  );

  INSERT INTO branches (
    db_name,
    branch_id,
    parent_branch_id,
    base_timestamp,
    status,
    created_by
  ) VALUES (
    v_db_name,
    v_branch_id,
    v_parent,
    CURRENT_TIMESTAMP(6),
    'ACTIVE',
    v_actor
  );

  SELECT
    db_name,
    branch_id,
    parent_branch_id,
    base_timestamp,
    status,
    created_by,
    created_at
  FROM branches
  WHERE db_name = v_db_name
    AND branch_id = v_branch_id;
END //

-- ----------------------------------------------------------------------------
-- 2. sp_branches: list branches for a database (or all if NULL/empty)
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_branches(
  IN p_db_name VARCHAR(64)
)
BEGIN
  DECLARE v_db_name VARCHAR(64);
  SET v_db_name = NULLIF(TRIM(COALESCE(p_db_name, '')), '');

  SELECT
    b.db_name,
    b.branch_id,
    b.parent_branch_id,
    b.base_timestamp,
    b.status,
    b.created_by,
    b.created_at
  FROM branches b
  WHERE (v_db_name IS NULL OR b.db_name = v_db_name)
  ORDER BY b.db_name ASC, b.created_at ASC, b.branch_id ASC;
END //

-- ----------------------------------------------------------------------------
-- 3. sp_branch_get: fetch metadata for a single branch
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_branch_get(
  IN p_db_name   VARCHAR(64),
  IN p_branch_id VARCHAR(64)
)
BEGIN
  DECLARE v_exists INT DEFAULT 0;
  DECLARE v_db_name VARCHAR(64);
  DECLARE v_branch_id VARCHAR(64);

  SET v_db_name = TRIM(COALESCE(p_db_name, ''));
  SET v_branch_id = TRIM(COALESCE(p_branch_id, ''));

  SELECT COUNT(*)
    INTO v_exists
    FROM branches
   WHERE db_name = v_db_name
     AND branch_id = v_branch_id;

  IF v_exists = 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Branch does not exist for target database';
  END IF;

  SELECT
    db_name,
    branch_id,
    parent_branch_id,
    base_timestamp,
    status,
    created_by,
    created_at
  FROM branches
  WHERE db_name = v_db_name
    AND branch_id = v_branch_id;
END //

-- ----------------------------------------------------------------------------
-- 4. sp_branch_close: mark a non-main branch as CLOSED
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_branch_close(
  IN p_db_name   VARCHAR(64),
  IN p_branch_id VARCHAR(64)
)
BEGIN
  DECLARE v_status VARCHAR(16) DEFAULT NULL;
  DECLARE v_db_name VARCHAR(64);
  DECLARE v_branch_id VARCHAR(64);

  SET v_db_name = TRIM(COALESCE(p_db_name, ''));
  SET v_branch_id = TRIM(COALESCE(p_branch_id, ''));

  IF v_branch_id = 'main' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot close reserved main branch';
  END IF;

  SELECT status
    INTO v_status
    FROM branches
   WHERE db_name = v_db_name
     AND branch_id = v_branch_id;

  IF v_status IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Branch does not exist for target database';
  END IF;

  IF v_status = 'CLOSED' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Branch is already CLOSED';
  END IF;

  UPDATE branches
     SET status = 'CLOSED'
   WHERE db_name = v_db_name
     AND branch_id = v_branch_id;

  SELECT
    db_name,
    branch_id,
    parent_branch_id,
    base_timestamp,
    status,
    created_by,
    created_at
  FROM branches
  WHERE db_name = v_db_name
    AND branch_id = v_branch_id;
END //

-- ----------------------------------------------------------------------------
-- 5. sp_branch_write: append an isolated delta onto an ACTIVE branch
--    without mutating the live target table on main
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_branch_write(
  IN p_db_name    VARCHAR(64),
  IN p_table_name VARCHAR(64),
  IN p_branch_id  VARCHAR(64),
  IN p_entity_pk  VARCHAR(128),
  IN p_op_type    ENUM('INSERT', 'UPDATE', 'DELETE'),
  IN p_row_data   JSON,
  IN p_acted_by   VARCHAR(120)
)
BEGIN
  DECLARE v_db_name VARCHAR(64);
  DECLARE v_table_name VARCHAR(64);
  DECLARE v_branch_id VARCHAR(64);
  DECLARE v_entity_pk VARCHAR(128);
  DECLARE v_branch_status VARCHAR(16) DEFAULT NULL;
  DECLARE v_registered INT DEFAULT 0;
  DECLARE v_row_data JSON;
  DECLARE v_actor VARCHAR(120);

  SET v_db_name = TRIM(COALESCE(p_db_name, ''));
  SET v_table_name = TRIM(COALESCE(p_table_name, ''));
  SET v_branch_id = TRIM(COALESCE(p_branch_id, ''));
  SET v_entity_pk = TRIM(COALESCE(p_entity_pk, ''));

  IF v_branch_id = 'main' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot write branch delta directly to live branch main; use standard SQL DML on main';
  END IF;

  SELECT status
    INTO v_branch_status
    FROM branches
   WHERE db_name = v_db_name
     AND branch_id = v_branch_id;

  IF v_branch_status IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Branch does not exist for target database';
  END IF;

  IF v_branch_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot write to a non-ACTIVE branch';
  END IF;

  SELECT COUNT(*)
    INTO v_registered
    FROM tables_reg
   WHERE db_name = v_db_name
     AND table_name = v_table_name;

  IF v_registered = 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target table is not registered in temporal';
  END IF;

  IF v_entity_pk = '' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'p_entity_pk is required';
  END IF;

  SET v_row_data = p_row_data;
  IF v_row_data IS NULL THEN
    IF p_op_type = 'DELETE' THEN
      SELECT al.row_data
        INTO v_row_data
        FROM ledger al
       WHERE al.db_name = v_db_name
         AND al.table_name = v_table_name
         AND al.entity_pk = v_entity_pk
       ORDER BY al.valid_from DESC, al.ledger_id DESC
       LIMIT 1;
      SET v_row_data = COALESCE(v_row_data, JSON_OBJECT());
    ELSE
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'p_row_data JSON snapshot is required';
    END IF;
  END IF;

  SET v_actor = COALESCE(
    NULLIF(TRIM(p_acted_by), ''),
    NULLIF(@actor, ''),
    CURRENT_USER()
  );

  INSERT INTO ledger (
    db_name,
    table_name,
    entity_pk,
    branch_id,
    row_data,
    op_type,
    acted_by
  ) VALUES (
    v_db_name,
    v_table_name,
    v_entity_pk,
    v_branch_id,
    v_row_data,
    p_op_type,
    v_actor
  );

  SELECT
    ledger_id,
    db_name,
    table_name,
    entity_pk,
    branch_id,
    op_type,
    acted_by,
    valid_from,
    row_hash
  FROM ledger
  WHERE ledger_id = LAST_INSERT_ID();
END //

-- ----------------------------------------------------------------------------
-- 6. sp_branch_insert: plain-SQL INSERT on an isolated branch (zero JSON)
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_branch_insert(
  IN p_db_name    VARCHAR(64),
  IN p_table_name VARCHAR(64),
  IN p_branch_id  VARCHAR(64),
  IN p_columns    TEXT,
  IN p_values     TEXT,
  IN p_acted_by   VARCHAR(120)
)
SQL SECURITY INVOKER
BEGIN
  DECLARE v_db_name VARCHAR(64);
  DECLARE v_table_name VARCHAR(64);
  DECLARE v_branch_id VARCHAR(64);
  DECLARE v_cols TEXT;
  DECLARE v_vals TEXT;
  DECLARE v_branch_status VARCHAR(16) DEFAULT NULL;
  DECLARE v_pk_col VARCHAR(64) DEFAULT NULL;
  DECLARE v_is_auto INT DEFAULT 0;
  DECLARE v_has_pk INT DEFAULT 0;
  DECLARE v_safe_db VARCHAR(128);
  DECLARE v_safe_tbl VARCHAR(128);
  DECLARE v_safe_pk VARCHAR(128);
  DECLARE v_json_args LONGTEXT;
  DECLARE v_lock_name VARCHAR(160);
  DECLARE v_got_lock INT DEFAULT 0;
  DECLARE v_ledger_max BIGINT UNSIGNED DEFAULT 0;
  DECLARE v_next_id BIGINT UNSIGNED DEFAULT 1;
  DECLARE v_new_pk VARCHAR(128);
  DECLARE v_new_json JSON;

  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    IF v_got_lock = 1 THEN
      DO RELEASE_LOCK(v_lock_name);
    END IF;
    SET @_te_sql = NULL, @_te_live_max = NULL, @_te_pk = NULL, @_te_json = NULL;
    DROP TEMPORARY TABLE IF EXISTS tmp_branch_row;
    RESIGNAL;
  END;

  SET SESSION group_concat_max_len = 1000000;

  SET v_db_name = TRIM(COALESCE(p_db_name, ''));
  SET v_table_name = TRIM(COALESCE(p_table_name, ''));
  SET v_branch_id = TRIM(COALESCE(p_branch_id, ''));
  SET v_cols = TRIM(COALESCE(p_columns, ''));
  SET v_vals = TRIM(COALESCE(p_values, ''));

  IF v_branch_id = 'main' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot use sp_branch_insert on live branch main; use standard SQL INSERT on main';
  END IF;

  SELECT status
    INTO v_branch_status
    FROM branches
   WHERE db_name = v_db_name
     AND branch_id = v_branch_id;

  IF v_branch_status IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Branch does not exist for target database';
  END IF;

  IF v_branch_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot write to a non-ACTIVE branch';
  END IF;

  SELECT MAX(pk_column)
    INTO v_pk_col
    FROM tables_reg
   WHERE db_name = v_db_name
     AND table_name = v_table_name;

  IF v_pk_col IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target table is not registered in temporal';
  END IF;

  IF v_cols = '' OR v_vals = '' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'p_columns and p_values are required';
  END IF;

  SELECT COUNT(*)
    INTO v_is_auto
    FROM INFORMATION_SCHEMA.COLUMNS
   WHERE TABLE_SCHEMA = v_db_name
     AND TABLE_NAME = v_table_name
     AND COLUMN_NAME = v_pk_col
     AND LOWER(EXTRA) LIKE '%auto_increment%';

  SELECT
    GROUP_CONCAT(
      CONCAT('\'', REPLACE(REPLACE(COLUMN_NAME, '\\', '\\\\'), '\'', '\'\''), '\', `', REPLACE(COLUMN_NAME, '`', '``'), '`')
      ORDER BY ORDINAL_POSITION ASC
      SEPARATOR ', '
    )
    INTO v_json_args
    FROM INFORMATION_SCHEMA.COLUMNS
   WHERE TABLE_SCHEMA = v_db_name
     AND TABLE_NAME = v_table_name;

  SET v_safe_db  = CONCAT('`', REPLACE(v_db_name, '`', '``'), '`');
  SET v_safe_tbl = CONCAT('`', REPLACE(v_table_name, '`', '``'), '`');
  SET v_safe_pk  = CONCAT('`', REPLACE(v_pk_col, '`', '``'), '`');

  DROP TEMPORARY TABLE IF EXISTS tmp_branch_row;
  SET @_te_sql = CONCAT('CREATE TEMPORARY TABLE tmp_branch_row LIKE ', v_safe_db, '.', v_safe_tbl);
  PREPARE stmt_br_tmp FROM @_te_sql;
  SET @_te_sql = NULL;
  EXECUTE stmt_br_tmp;
  DEALLOCATE PREPARE stmt_br_tmp;

  SET v_has_pk = FIND_IN_SET(
    LOWER(v_pk_col),
    REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(LOWER(v_cols), ' ', ''), '`', ''), '\t', ''), '\n', ''), '\r', '')
  );

  IF v_has_pk = 0 AND v_is_auto > 0 THEN
    SET v_lock_name = CONCAT('te_pk:', LEFT(SHA2(CONCAT(v_db_name, CHAR(0), v_table_name), 256), 48));
    SELECT GET_LOCK(v_lock_name, 5) INTO v_got_lock;
    IF v_got_lock <> 1 THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'Timed out acquiring synthetic PK lock';
    END IF;

    SET @_te_live_max = 0;
    SET @_te_sql = CONCAT('SELECT COALESCE(MAX(', v_safe_pk, '), 0) INTO @_te_live_max FROM ', v_safe_db, '.', v_safe_tbl);
    PREPARE stmt_br_max FROM @_te_sql;
    SET @_te_sql = NULL;
    EXECUTE stmt_br_max;
    DEALLOCATE PREPARE stmt_br_max;

    SELECT COALESCE(MAX(CAST(entity_pk AS UNSIGNED)), 0)
      INTO v_ledger_max
      FROM ledger
     WHERE db_name = v_db_name
       AND table_name = v_table_name
       AND entity_pk REGEXP '^[0-9]+$';

    SET v_next_id = GREATEST(COALESCE(@_te_live_max, 0), v_ledger_max) + 1;
    SET @_te_live_max = NULL;

    SET @_te_sql = CONCAT(
      'INSERT INTO tmp_branch_row (', v_safe_pk, ', ', v_cols, ') VALUES (', v_next_id, ', ', v_vals, ')'
    );
  ELSE
    SET @_te_sql = CONCAT(
      'INSERT INTO tmp_branch_row (', v_cols, ') VALUES (', v_vals, ')'
    );
  END IF;

  PREPARE stmt_br_ins FROM @_te_sql;
  SET @_te_sql = NULL;
  EXECUTE stmt_br_ins;
  DEALLOCATE PREPARE stmt_br_ins;

  IF v_got_lock = 1 THEN
    DO RELEASE_LOCK(v_lock_name);
    SET v_got_lock = 0;
  END IF;

  SET @_te_pk = NULL;
  SET @_te_json = NULL;
  SET @_te_sql = CONCAT(
    'SELECT CAST(', v_safe_pk, ' AS CHAR), JSON_OBJECT(', v_json_args, ') INTO @_te_pk, @_te_json FROM tmp_branch_row LIMIT 1'
  );
  PREPARE stmt_br_ser FROM @_te_sql;
  SET @_te_sql = NULL;
  EXECUTE stmt_br_ser;
  DEALLOCATE PREPARE stmt_br_ser;

  SET v_new_pk = @_te_pk;
  SET v_new_json = @_te_json;
  SET @_te_pk = NULL;
  SET @_te_json = NULL;

  DROP TEMPORARY TABLE IF EXISTS tmp_branch_row;

  CALL sp_branch_write(v_db_name, v_table_name, v_branch_id, v_new_pk, 'INSERT', v_new_json, p_acted_by);
END //

-- ----------------------------------------------------------------------------
-- 7. sp_branch_update: plain-SQL UPDATE SET clause on an isolated branch
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_branch_update(
  IN p_db_name    VARCHAR(64),
  IN p_table_name VARCHAR(64),
  IN p_branch_id  VARCHAR(64),
  IN p_entity_pk  VARCHAR(128),
  IN p_set_clause TEXT,
  IN p_acted_by   VARCHAR(120)
)
SQL SECURITY INVOKER
BEGIN
  DECLARE v_db_name VARCHAR(64);
  DECLARE v_table_name VARCHAR(64);
  DECLARE v_branch_id VARCHAR(64);
  DECLARE v_entity_pk VARCHAR(128);
  DECLARE v_set_clause TEXT;
  DECLARE v_branch_status VARCHAR(16) DEFAULT NULL;
  DECLARE v_pk_col VARCHAR(64) DEFAULT NULL;
  DECLARE v_cur_op VARCHAR(16) DEFAULT NULL;
  DECLARE v_cur_json JSON DEFAULT NULL;
  DECLARE v_safe_db VARCHAR(128);
  DECLARE v_safe_tbl VARCHAR(128);
  DECLARE v_safe_pk VARCHAR(128);
  DECLARE v_col_list LONGTEXT;
  DECLARE v_jt_cols LONGTEXT;
  DECLARE v_json_args LONGTEXT;
  DECLARE v_new_pk VARCHAR(128);
  DECLARE v_new_json JSON;

  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    SET @_te_sql = NULL, @_te_cur_json = NULL, @_te_pk = NULL, @_te_json = NULL;
    DROP TEMPORARY TABLE IF EXISTS tmp_branch_row;
    RESIGNAL;
  END;

  SET SESSION group_concat_max_len = 1000000;

  SET v_db_name = TRIM(COALESCE(p_db_name, ''));
  SET v_table_name = TRIM(COALESCE(p_table_name, ''));
  SET v_branch_id = TRIM(COALESCE(p_branch_id, ''));
  SET v_entity_pk = TRIM(COALESCE(p_entity_pk, ''));
  SET v_set_clause = TRIM(COALESCE(p_set_clause, ''));

  IF v_branch_id = 'main' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot use sp_branch_update on live branch main; use standard SQL UPDATE on main';
  END IF;

  SELECT status
    INTO v_branch_status
    FROM branches
   WHERE db_name = v_db_name
     AND branch_id = v_branch_id;

  IF v_branch_status IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Branch does not exist for target database';
  END IF;

  IF v_branch_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot write to a non-ACTIVE branch';
  END IF;

  SELECT MAX(pk_column)
    INTO v_pk_col
    FROM tables_reg
   WHERE db_name = v_db_name
     AND table_name = v_table_name;

  IF v_pk_col IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target table is not registered in temporal';
  END IF;

  IF v_entity_pk = '' OR v_set_clause = '' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'p_entity_pk and p_set_clause are required';
  END IF;

  WITH RECURSIVE branch_lineage AS (
    SELECT
      b.db_name,
      b.branch_id,
      b.parent_branch_id,
      b.base_timestamp,
      0 AS depth,
      CURRENT_TIMESTAMP(6) AS effective_cutoff
    FROM branches b
    WHERE b.db_name = v_db_name
      AND b.branch_id = v_branch_id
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
  )
  SELECT al.op_type, al.row_data
    INTO v_cur_op, v_cur_json
    FROM ledger al
    INNER JOIN branch_lineage bl
      ON al.db_name = bl.db_name
     AND al.branch_id = bl.branch_id
   WHERE al.db_name = v_db_name
     AND al.table_name = v_table_name
     AND al.entity_pk = v_entity_pk
     AND al.valid_from <= bl.effective_cutoff
   ORDER BY bl.depth ASC, al.valid_from DESC, al.ledger_id DESC
   LIMIT 1;

  IF v_cur_op IS NULL OR v_cur_op = 'DELETE' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Row does not exist on target branch';
  END IF;

  SELECT
    GROUP_CONCAT(
      CONCAT('`', REPLACE(COLUMN_NAME, '`', '``'), '`')
      ORDER BY ORDINAL_POSITION ASC
      SEPARATOR ', '
    ),
    GROUP_CONCAT(
      CONCAT(
        '`', REPLACE(COLUMN_NAME, '`', '``'), '` ',
        COLUMN_TYPE,
        ' PATH ''$."', REPLACE(REPLACE(REPLACE(COLUMN_NAME, '\\', '\\\\\\\\'), '"', '\\\\"'), '\'', '\'\''), '"'' NULL ON EMPTY NULL ON ERROR'
      )
      ORDER BY ORDINAL_POSITION ASC
      SEPARATOR ', '
    ),
    GROUP_CONCAT(
      CONCAT('\'', REPLACE(REPLACE(COLUMN_NAME, '\\', '\\\\'), '\'', '\'\''), '\', `', REPLACE(COLUMN_NAME, '`', '``'), '`')
      ORDER BY ORDINAL_POSITION ASC
      SEPARATOR ', '
    )
    INTO v_col_list, v_jt_cols, v_json_args
    FROM INFORMATION_SCHEMA.COLUMNS
   WHERE TABLE_SCHEMA = v_db_name
     AND TABLE_NAME = v_table_name;

  SET v_safe_db  = CONCAT('`', REPLACE(v_db_name, '`', '``'), '`');
  SET v_safe_tbl = CONCAT('`', REPLACE(v_table_name, '`', '``'), '`');
  SET v_safe_pk  = CONCAT('`', REPLACE(v_pk_col, '`', '``'), '`');

  DROP TEMPORARY TABLE IF EXISTS tmp_branch_row;
  SET @_te_sql = CONCAT('CREATE TEMPORARY TABLE tmp_branch_row LIKE ', v_safe_db, '.', v_safe_tbl);
  PREPARE stmt_bu_tmp FROM @_te_sql;
  SET @_te_sql = NULL;
  EXECUTE stmt_bu_tmp;
  DEALLOCATE PREPARE stmt_bu_tmp;

  SET @_te_cur_json = v_cur_json;
  SET @_te_sql = CONCAT(
    'INSERT INTO tmp_branch_row (', v_col_list, ') ',
    'SELECT ', v_col_list, ' FROM JSON_TABLE(@_te_cur_json, ''$'' COLUMNS (', v_jt_cols, ')) jt'
  );
  PREPARE stmt_bu_seed FROM @_te_sql;
  SET @_te_sql = NULL;
  EXECUTE stmt_bu_seed;
  DEALLOCATE PREPARE stmt_bu_seed;
  SET @_te_cur_json = NULL;

  SET @_te_sql = CONCAT('UPDATE tmp_branch_row SET ', v_set_clause);
  PREPARE stmt_bu_upd FROM @_te_sql;
  SET @_te_sql = NULL;
  EXECUTE stmt_bu_upd;
  DEALLOCATE PREPARE stmt_bu_upd;

  SET @_te_pk = NULL;
  SET @_te_json = NULL;
  SET @_te_sql = CONCAT(
    'SELECT CAST(', v_safe_pk, ' AS CHAR), JSON_OBJECT(', v_json_args, ') INTO @_te_pk, @_te_json FROM tmp_branch_row LIMIT 1'
  );
  PREPARE stmt_bu_ser FROM @_te_sql;
  SET @_te_sql = NULL;
  EXECUTE stmt_bu_ser;
  DEALLOCATE PREPARE stmt_bu_ser;

  SET v_new_pk = @_te_pk;
  SET v_new_json = @_te_json;
  SET @_te_pk = NULL;
  SET @_te_json = NULL;

  DROP TEMPORARY TABLE IF EXISTS tmp_branch_row;

  IF NOT (v_new_pk <=> v_entity_pk) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot change primary key column in sp_branch_update';
  END IF;

  CALL sp_branch_write(v_db_name, v_table_name, v_branch_id, v_entity_pk, 'UPDATE', v_new_json, p_acted_by);
END //

-- ----------------------------------------------------------------------------
-- 8. sp_branch_delete: plain-SQL DELETE on an isolated branch (zero JSON)
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_branch_delete(
  IN p_db_name    VARCHAR(64),
  IN p_table_name VARCHAR(64),
  IN p_branch_id  VARCHAR(64),
  IN p_entity_pk  VARCHAR(128),
  IN p_acted_by   VARCHAR(120)
)
BEGIN
  DECLARE v_db_name VARCHAR(64);
  DECLARE v_table_name VARCHAR(64);
  DECLARE v_branch_id VARCHAR(64);
  DECLARE v_entity_pk VARCHAR(128);
  DECLARE v_branch_status VARCHAR(16) DEFAULT NULL;
  DECLARE v_pk_col VARCHAR(64) DEFAULT NULL;
  DECLARE v_cur_op VARCHAR(16) DEFAULT NULL;

  SET v_db_name = TRIM(COALESCE(p_db_name, ''));
  SET v_table_name = TRIM(COALESCE(p_table_name, ''));
  SET v_branch_id = TRIM(COALESCE(p_branch_id, ''));
  SET v_entity_pk = TRIM(COALESCE(p_entity_pk, ''));

  IF v_branch_id = 'main' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot use sp_branch_delete on live branch main; use standard SQL DELETE on main';
  END IF;

  SELECT status
    INTO v_branch_status
    FROM branches
   WHERE db_name = v_db_name
     AND branch_id = v_branch_id;

  IF v_branch_status IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Branch does not exist for target database';
  END IF;

  IF v_branch_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Cannot write to a non-ACTIVE branch';
  END IF;

  SELECT MAX(pk_column)
    INTO v_pk_col
    FROM tables_reg
   WHERE db_name = v_db_name
     AND table_name = v_table_name;

  IF v_pk_col IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target table is not registered in temporal';
  END IF;

  IF v_entity_pk = '' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'p_entity_pk is required';
  END IF;

  WITH RECURSIVE branch_lineage AS (
    SELECT
      b.db_name,
      b.branch_id,
      b.parent_branch_id,
      b.base_timestamp,
      0 AS depth,
      CURRENT_TIMESTAMP(6) AS effective_cutoff
    FROM branches b
    WHERE b.db_name = v_db_name
      AND b.branch_id = v_branch_id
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
  )
  SELECT al.op_type
    INTO v_cur_op
    FROM ledger al
    INNER JOIN branch_lineage bl
      ON al.db_name = bl.db_name
     AND al.branch_id = bl.branch_id
   WHERE al.db_name = v_db_name
     AND al.table_name = v_table_name
     AND al.entity_pk = v_entity_pk
     AND al.valid_from <= bl.effective_cutoff
   ORDER BY bl.depth ASC, al.valid_from DESC, al.ledger_id DESC
   LIMIT 1;

  IF v_cur_op IS NULL OR v_cur_op = 'DELETE' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Row does not exist on target branch';
  END IF;

  CALL sp_branch_write(v_db_name, v_table_name, v_branch_id, v_entity_pk, 'DELETE', NULL, p_acted_by);
END //

DELIMITER ;

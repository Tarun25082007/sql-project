-- ============================================================================
-- Reusable Temporal Engine: 3-Way Branch Diff & Merge Stored Procedures
-- Target: temporal (MySQL 8.0+ InnoDB)
-- Owner: Farhan
-- ============================================================================

USE temporal;

DROP PROCEDURE IF EXISTS _sp_state;
DROP PROCEDURE IF EXISTS _sp_3way_diff;
DROP PROCEDURE IF EXISTS _sp_sync_live_row;
DROP PROCEDURE IF EXISTS sp_diff;
DROP PROCEDURE IF EXISTS sp_merge;
DROP PROCEDURE IF EXISTS sp_conflicts;
DROP PROCEDURE IF EXISTS sp_resolve;

DELIMITER //

-- ----------------------------------------------------------------------------
-- Internal Helper: _sp_state
-- Reconstructs per-PK latest state on (p_branch_id <= p_cutoff_ts) into
-- temporary table tmp_reconstructed_state.
-- ----------------------------------------------------------------------------
CREATE PROCEDURE _sp_state(
  IN p_db_name    VARCHAR(64),
  IN p_table_name VARCHAR(64),
  IN p_branch_id  VARCHAR(64),
  IN p_cutoff_ts  DATETIME(6)
)
BEGIN
  DROP TEMPORARY TABLE IF EXISTS tmp_reconstructed_state;
  CREATE TEMPORARY TABLE tmp_reconstructed_state (
    entity_pk  VARCHAR(128) NOT NULL PRIMARY KEY,
    present    TINYINT(1)   NOT NULL,
    row_data   JSON         NULL,
    valid_from DATETIME(6)  NULL
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

  INSERT INTO tmp_reconstructed_state (entity_pk, present, row_data, valid_from)
  WITH RECURSIVE lin AS (
    SELECT
      b.branch_id,
      b.parent_branch_id,
      b.base_timestamp,
      0 AS depth,
      p_cutoff_ts AS effective_cutoff
    FROM branches b
    WHERE b.db_name = p_db_name
      AND b.branch_id = p_branch_id
    UNION ALL
    SELECT
      p.branch_id,
      p.parent_branch_id,
      p.base_timestamp,
      l.depth + 1,
      LEAST(l.effective_cutoff, l.base_timestamp)
    FROM branches p
    INNER JOIN lin l
      ON p.db_name = p_db_name
     AND p.branch_id = l.parent_branch_id
  ),
  ranked AS (
    SELECT
      al.entity_pk,
      al.op_type,
      al.row_data,
      al.valid_from,
      ROW_NUMBER() OVER (
        PARTITION BY al.entity_pk
        ORDER BY l.depth ASC, al.valid_from DESC, al.ledger_id DESC
      ) AS rn
    FROM ledger al
    INNER JOIN lin l
      ON al.branch_id = l.branch_id
    WHERE al.db_name = p_db_name
      AND al.table_name = p_table_name
      AND al.valid_from <= l.effective_cutoff
  )
  SELECT
    entity_pk,
    IF(op_type = 'DELETE', 0, 1),
    IF(op_type = 'DELETE', NULL, row_data),
    valid_from
  FROM ranked
  WHERE rn = 1;
END //

-- ----------------------------------------------------------------------------
-- Internal Helper: _sp_3way_diff
-- Computes LCA (common ancestor) and populates tmp_3way_diff for a table.
-- ----------------------------------------------------------------------------
CREATE PROCEDURE _sp_3way_diff(
  IN  p_db_name       VARCHAR(64),
  IN  p_table_name    VARCHAR(64),
  IN  p_source_branch VARCHAR(64),
  IN  p_target_branch VARCHAR(64),
  OUT p_lca_branch    VARCHAR(64),
  OUT p_base_ts       DATETIME(6)
)
BEGIN
  DECLARE v_registered INT DEFAULT 0;
  DECLARE v_src_exists INT DEFAULT 0;
  DECLARE v_tgt_exists INT DEFAULT 0;
  DECLARE v_now DATETIME(6);

  IF p_source_branch = p_target_branch THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Source and target branches must be different';
  END IF;

  SELECT COUNT(*)
    INTO v_registered
    FROM tables_reg
   WHERE db_name = p_db_name
     AND table_name = p_table_name;

  IF v_registered = 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target table is not registered in temporal';
  END IF;

  SELECT COUNT(*)
    INTO v_src_exists
    FROM branches
   WHERE db_name = p_db_name
     AND branch_id = p_source_branch;

  IF v_src_exists = 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Source branch does not exist for target database';
  END IF;

  SELECT COUNT(*)
    INTO v_tgt_exists
    FROM branches
   WHERE db_name = p_db_name
     AND branch_id = p_target_branch;

  IF v_tgt_exists = 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target branch does not exist for target database';
  END IF;

  SET v_now = CURRENT_TIMESTAMP(6);

  -- 1. Find Lowest Common Ancestor (LCA) and effective base timestamp
  DROP TEMPORARY TABLE IF EXISTS tmp_src_lineage;
  CREATE TEMPORARY TABLE tmp_src_lineage (
    branch_id        VARCHAR(64) NOT NULL PRIMARY KEY,
    depth            INT         NOT NULL,
    effective_cutoff DATETIME(6) NOT NULL
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

  INSERT INTO tmp_src_lineage (branch_id, depth, effective_cutoff)
  WITH RECURSIVE src_lin AS (
    SELECT
      b.branch_id,
      b.parent_branch_id,
      b.base_timestamp,
      0 AS depth,
      v_now AS effective_cutoff
    FROM branches b
    WHERE b.db_name = p_db_name
      AND b.branch_id = p_source_branch
    UNION ALL
    SELECT
      p.branch_id,
      p.parent_branch_id,
      p.base_timestamp,
      sl.depth + 1,
      LEAST(sl.effective_cutoff, sl.base_timestamp)
    FROM branches p
    INNER JOIN src_lin sl
      ON p.db_name = p_db_name
     AND p.branch_id = sl.parent_branch_id
  )
  SELECT branch_id, depth, effective_cutoff FROM src_lin;

  DROP TEMPORARY TABLE IF EXISTS tmp_tgt_lineage;
  CREATE TEMPORARY TABLE tmp_tgt_lineage (
    branch_id        VARCHAR(64) NOT NULL PRIMARY KEY,
    depth            INT         NOT NULL,
    effective_cutoff DATETIME(6) NOT NULL
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

  INSERT INTO tmp_tgt_lineage (branch_id, depth, effective_cutoff)
  WITH RECURSIVE tgt_lin AS (
    SELECT
      b.branch_id,
      b.parent_branch_id,
      b.base_timestamp,
      0 AS depth,
      v_now AS effective_cutoff
    FROM branches b
    WHERE b.db_name = p_db_name
      AND b.branch_id = p_target_branch
    UNION ALL
    SELECT
      p.branch_id,
      p.parent_branch_id,
      p.base_timestamp,
      tl.depth + 1,
      LEAST(tl.effective_cutoff, tl.base_timestamp)
    FROM branches p
    INNER JOIN tgt_lin tl
      ON p.db_name = p_db_name
     AND p.branch_id = tl.parent_branch_id
  )
  SELECT branch_id, depth, effective_cutoff FROM tgt_lin;

  SET p_lca_branch = NULL;
  SET p_base_ts = NULL;

  SELECT s.branch_id, LEAST(s.effective_cutoff, t.effective_cutoff)
    INTO p_lca_branch, p_base_ts
    FROM tmp_src_lineage s
    INNER JOIN tmp_tgt_lineage t
      ON s.branch_id = t.branch_id
   ORDER BY (s.depth + t.depth) ASC, s.depth ASC
   LIMIT 1;

  IF p_lca_branch IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'No common ancestor found between source and target branches';
  END IF;

  -- 2. Reconstruct Base, Source, and Target states using shared helper
  DROP TEMPORARY TABLE IF EXISTS tmp_base_state;
  CREATE TEMPORARY TABLE tmp_base_state (
    entity_pk  VARCHAR(128) NOT NULL PRIMARY KEY,
    present    TINYINT(1)   NOT NULL,
    row_data   JSON         NULL,
    valid_from DATETIME(6)  NULL
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

  CALL _sp_state(p_db_name, p_table_name, p_lca_branch, p_base_ts);
  INSERT INTO tmp_base_state SELECT * FROM tmp_reconstructed_state;

  DROP TEMPORARY TABLE IF EXISTS tmp_src_state;
  CREATE TEMPORARY TABLE tmp_src_state (
    entity_pk  VARCHAR(128) NOT NULL PRIMARY KEY,
    present    TINYINT(1)   NOT NULL,
    row_data   JSON         NULL,
    valid_from DATETIME(6)  NULL
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

  CALL _sp_state(p_db_name, p_table_name, p_source_branch, v_now);
  INSERT INTO tmp_src_state SELECT * FROM tmp_reconstructed_state;

  DROP TEMPORARY TABLE IF EXISTS tmp_tgt_state;
  CREATE TEMPORARY TABLE tmp_tgt_state (
    entity_pk  VARCHAR(128) NOT NULL PRIMARY KEY,
    present    TINYINT(1)   NOT NULL,
    row_data   JSON         NULL,
    valid_from DATETIME(6)  NULL
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

  CALL _sp_state(p_db_name, p_table_name, p_target_branch, v_now);
  INSERT INTO tmp_tgt_state SELECT * FROM tmp_reconstructed_state;

  DROP TEMPORARY TABLE IF EXISTS tmp_reconstructed_state;

  -- 3. Collect all entity_pk values across Base, Source, Target
  DROP TEMPORARY TABLE IF EXISTS tmp_all_pks;
  CREATE TEMPORARY TABLE tmp_all_pks (
    entity_pk VARCHAR(128) NOT NULL PRIMARY KEY
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

  INSERT INTO tmp_all_pks (entity_pk)
  SELECT entity_pk FROM tmp_base_state
  UNION
  SELECT entity_pk FROM tmp_src_state
  UNION
  SELECT entity_pk FROM tmp_tgt_state;

  -- 4. Build 3-way diff classification
  DROP TEMPORARY TABLE IF EXISTS tmp_3way_diff;
  CREATE TEMPORARY TABLE tmp_3way_diff (
    entity_pk       VARCHAR(128) NOT NULL PRIMARY KEY,
    diff_status     VARCHAR(16)  NOT NULL,
    has_conflict    TINYINT(1)   NOT NULL,
    base_present    TINYINT(1)   NOT NULL,
    src_present     TINYINT(1)   NOT NULL,
    tgt_present     TINYINT(1)   NOT NULL,
    base_snapshot   JSON         NULL,
    source_snapshot JSON         NULL,
    target_snapshot JSON         NULL,
    src_valid_from  DATETIME(6)  NULL,
    tgt_valid_from  DATETIME(6)  NULL
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

  INSERT INTO tmp_3way_diff (
    entity_pk,
    diff_status,
    has_conflict,
    base_present,
    src_present,
    tgt_present,
    base_snapshot,
    source_snapshot,
    target_snapshot,
    src_valid_from,
    tgt_valid_from
  )
  SELECT
    k.entity_pk,
    CASE
      WHEN (COALESCE(s.present, 0) <=> COALESCE(b.present, 0) AND s.row_data <=> b.row_data)
       AND (COALESCE(t.present, 0) <=> COALESCE(b.present, 0) AND t.row_data <=> b.row_data)
        THEN 'UNCHANGED'
      WHEN NOT (COALESCE(s.present, 0) <=> COALESCE(b.present, 0) AND s.row_data <=> b.row_data)
       AND (COALESCE(t.present, 0) <=> COALESCE(b.present, 0) AND t.row_data <=> b.row_data)
        THEN CASE
          WHEN COALESCE(b.present, 0) = 0 AND COALESCE(s.present, 0) = 1 THEN 'ADDED'
          WHEN COALESCE(b.present, 0) = 1 AND COALESCE(s.present, 0) = 0 THEN 'DELETED'
          ELSE 'MODIFIED'
        END
      WHEN (COALESCE(s.present, 0) <=> COALESCE(b.present, 0) AND s.row_data <=> b.row_data)
       AND NOT (COALESCE(t.present, 0) <=> COALESCE(b.present, 0) AND t.row_data <=> b.row_data)
        THEN 'TARGET_ONLY'
      WHEN (COALESCE(s.present, 0) <=> COALESCE(t.present, 0) AND s.row_data <=> t.row_data)
        THEN 'CONVERGENT'
      ELSE 'CONFLICT'
    END AS diff_status,
    CASE
      WHEN NOT (COALESCE(s.present, 0) <=> COALESCE(b.present, 0) AND s.row_data <=> b.row_data)
       AND NOT (COALESCE(t.present, 0) <=> COALESCE(b.present, 0) AND t.row_data <=> b.row_data)
       AND NOT (COALESCE(s.present, 0) <=> COALESCE(t.present, 0) AND s.row_data <=> t.row_data)
        THEN 1
      ELSE 0
    END AS has_conflict,
    COALESCE(b.present, 0),
    COALESCE(s.present, 0),
    COALESCE(t.present, 0),
    b.row_data,
    s.row_data,
    t.row_data,
    s.valid_from,
    t.valid_from
  FROM tmp_all_pks k
  LEFT JOIN tmp_base_state b ON k.entity_pk = b.entity_pk
  LEFT JOIN tmp_src_state  s ON k.entity_pk = s.entity_pk
  LEFT JOIN tmp_tgt_state  t ON k.entity_pk = t.entity_pk;

  DROP TEMPORARY TABLE IF EXISTS tmp_src_lineage;
  DROP TEMPORARY TABLE IF EXISTS tmp_tgt_lineage;
  DROP TEMPORARY TABLE IF EXISTS tmp_base_state;
  DROP TEMPORARY TABLE IF EXISTS tmp_src_state;
  DROP TEMPORARY TABLE IF EXISTS tmp_tgt_state;
  DROP TEMPORARY TABLE IF EXISTS tmp_all_pks;
END //

-- ----------------------------------------------------------------------------
-- Internal Helper: _sp_sync_live_row
-- Applies a merged/resolved change onto the live target table on main while
-- suppressing audit triggers (since sp_merge/sp_resolve writes to ledger).
-- ----------------------------------------------------------------------------
CREATE PROCEDURE _sp_sync_live_row(
  IN p_db_name    VARCHAR(64),
  IN p_table_name VARCHAR(64),
  IN p_entity_pk  VARCHAR(128),
  IN p_op_type    ENUM('INSERT', 'UPDATE', 'DELETE'),
  IN p_row_data   JSON
)
BEGIN
  DECLARE v_pk_col VARCHAR(64) DEFAULT NULL;
  DECLARE v_pk_type VARCHAR(128) DEFAULT NULL;
  DECLARE v_safe_db VARCHAR(128);
  DECLARE v_safe_tbl VARCHAR(128);
  DECLARE v_safe_pk VARCHAR(128);
  DECLARE v_col_list LONGTEXT DEFAULT NULL;
  DECLARE v_sel_list LONGTEXT DEFAULT NULL;
  DECLARE v_jt_cols LONGTEXT DEFAULT NULL;
  DECLARE v_upd_list LONGTEXT DEFAULT NULL;

  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    SET @_te_suppress_trigger = NULL,
        @_te_sync_sql = NULL,
        @_te_sync_json = NULL,
        @_te_sync_pk = NULL;
    RESIGNAL;
  END;

  SET SESSION group_concat_max_len = 1000000;

  SELECT MAX(pk_column)
    INTO v_pk_col
    FROM tables_reg
   WHERE db_name = p_db_name
     AND table_name = p_table_name;

  IF v_pk_col IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target table is not registered in temporal';
  END IF;

  SET v_safe_db  = CONCAT('`', REPLACE(p_db_name, '`', '``'), '`');
  SET v_safe_tbl = CONCAT('`', REPLACE(p_table_name, '`', '``'), '`');
  SET v_safe_pk  = CONCAT('`', REPLACE(v_pk_col, '`', '``'), '`');

  SET @_te_suppress_trigger = 1;

  IF p_op_type = 'DELETE' THEN
    SELECT COLUMN_TYPE
      INTO v_pk_type
      FROM INFORMATION_SCHEMA.COLUMNS
     WHERE TABLE_SCHEMA = p_db_name
       AND TABLE_NAME = p_table_name
       AND COLUMN_NAME = v_pk_col;

    IF v_pk_type IS NULL THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'Primary key column not found in target table';
    END IF;

    SET @_te_sync_pk = p_entity_pk;
    SET @_te_sync_sql = CONCAT(
      'DELETE FROM ', v_safe_db, '.', v_safe_tbl,
      ' WHERE ', v_safe_pk, ' = (',
      'SELECT jt.pk FROM JSON_TABLE(JSON_OBJECT(''pk'', @_te_sync_pk), ''$'' COLUMNS (pk ', v_pk_type, ' PATH ''$.pk'')) jt',
      ')'
    );
    PREPARE stmt_sync_del FROM @_te_sync_sql;
    SET @_te_sync_sql = NULL;
    EXECUTE stmt_sync_del;
    DEALLOCATE PREPARE stmt_sync_del;
    SET @_te_sync_pk = NULL;
  ELSE
    IF p_row_data IS NULL THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'Row snapshot JSON is required to sync live table';
    END IF;

    SELECT
      GROUP_CONCAT(
        CONCAT('`', REPLACE(COLUMN_NAME, '`', '``'), '`')
        ORDER BY ORDINAL_POSITION ASC
        SEPARATOR ', '
      ),
      GROUP_CONCAT(
        CONCAT('jt.`', REPLACE(COLUMN_NAME, '`', '``'), '`')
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
        IF(
          COLUMN_NAME = v_pk_col,
          NULL,
          CONCAT('`', REPLACE(COLUMN_NAME, '`', '``'), '` = jt.`', REPLACE(COLUMN_NAME, '`', '``'), '`')
        )
        ORDER BY ORDINAL_POSITION ASC
        SEPARATOR ', '
      )
      INTO v_col_list, v_sel_list, v_jt_cols, v_upd_list
      FROM INFORMATION_SCHEMA.COLUMNS
     WHERE TABLE_SCHEMA = p_db_name
       AND TABLE_NAME = p_table_name
       AND UPPER(COALESCE(EXTRA, '')) NOT LIKE '%GENERATED%';

    IF v_col_list IS NULL OR v_col_list = '' THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'Target table has no writable columns in INFORMATION_SCHEMA';
    END IF;

    IF v_upd_list IS NULL OR v_upd_list = '' THEN
      SET v_upd_list = CONCAT(v_safe_pk, ' = jt.', v_safe_pk);
    END IF;

    SET @_te_sync_json = p_row_data;
    SET @_te_sync_sql = CONCAT(
      'INSERT INTO ', v_safe_db, '.', v_safe_tbl, ' (', v_col_list, ') ',
      'SELECT ', v_sel_list, ' FROM JSON_TABLE(@_te_sync_json, ''$'' COLUMNS (', v_jt_cols, ')) jt ',
      'ON DUPLICATE KEY UPDATE ', v_upd_list
    );
    PREPARE stmt_sync_up FROM @_te_sync_sql;
    SET @_te_sync_sql = NULL;
    EXECUTE stmt_sync_up;
    DEALLOCATE PREPARE stmt_sync_up;
    SET @_te_sync_json = NULL;
  END IF;

  SET @_te_suppress_trigger = NULL;
END //

-- ----------------------------------------------------------------------------
-- 1. sp_diff: side-by-side 3-way diff between source and target
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_diff(
  IN p_db_name       VARCHAR(64),
  IN p_table_name    VARCHAR(64),
  IN p_source_branch VARCHAR(64),
  IN p_target_branch VARCHAR(64)
)
BEGIN
  DECLARE v_lca_branch VARCHAR(64);
  DECLARE v_base_ts DATETIME(6);

  CALL _sp_3way_diff(
    TRIM(COALESCE(p_db_name, '')),
    TRIM(COALESCE(p_table_name, '')),
    TRIM(COALESCE(p_source_branch, '')),
    TRIM(COALESCE(p_target_branch, '')),
    v_lca_branch,
    v_base_ts
  );

  SELECT
    entity_pk,
    diff_status,
    has_conflict,
    v_lca_branch AS ancestor_branch,
    v_base_ts    AS base_timestamp,
    base_snapshot,
    source_snapshot,
    target_snapshot
  FROM tmp_3way_diff
  WHERE diff_status <> 'UNCHANGED'
  ORDER BY entity_pk ASC;

  DROP TEMPORARY TABLE IF EXISTS tmp_3way_diff;
END //

-- ----------------------------------------------------------------------------
-- 2. sp_merge: transactional 3-way merge with conflict staging
--    Supports single-table merge (p_table_name set) or full-DB merge (NULL/'')
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_merge(
  IN p_db_name       VARCHAR(64),
  IN p_table_name    VARCHAR(64),
  IN p_source_branch VARCHAR(64),
  IN p_target_branch VARCHAR(64),
  IN p_acted_by      VARCHAR(120)
)
BEGIN
  DECLARE v_db_name VARCHAR(64);
  DECLARE v_table_name VARCHAR(64);
  DECLARE v_source_branch VARCHAR(64);
  DECLARE v_target_branch VARCHAR(64);
  DECLARE v_src_status VARCHAR(16) DEFAULT NULL;
  DECLARE v_tgt_status VARCHAR(16) DEFAULT NULL;
  DECLARE v_registered INT DEFAULT 0;
  DECLARE v_lca_branch VARCHAR(64);
  DECLARE v_base_ts DATETIME(6) DEFAULT NULL;
  DECLARE v_open_conflicts INT DEFAULT 0;
  DECLARE v_new_conflicts INT DEFAULT 0;
  DECLARE v_rows_merged INT DEFAULT 0;
  DECLARE v_lock_count INT DEFAULT 0;
  DECLARE v_pending_other INT DEFAULT 0;
  DECLARE v_other_pending INT DEFAULT 0;
  DECLARE v_cur_table VARCHAR(64);
  DECLARE v_sync_pk VARCHAR(128);
  DECLARE v_sync_op ENUM('INSERT', 'UPDATE', 'DELETE');
  DECLARE v_sync_row JSON;
  DECLARE v_other_lca VARCHAR(64);
  DECLARE v_other_base_ts DATETIME(6);
  DECLARE v_done_tables INT DEFAULT 0;
  DECLARE v_actor VARCHAR(120);

  DECLARE cur_merge_tables CURSOR FOR
    SELECT table_name
      FROM tables_reg
     WHERE db_name = v_db_name
       AND (v_table_name = '' OR table_name = v_table_name)
     ORDER BY table_name ASC;

  DECLARE cur_merge_sync CURSOR FOR
    SELECT
      q.table_name,
      q.entity_pk,
      q.op_type,
      q.row_data
    FROM tmp_merge_queue q
    LEFT JOIN (
      SELECT
        TABLE_NAME,
        COUNT(DISTINCT REFERENCED_TABLE_NAME) AS fk_deps
      FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE
      WHERE TABLE_SCHEMA = v_db_name
        AND REFERENCED_TABLE_SCHEMA = v_db_name
        AND REFERENCED_TABLE_NAME IS NOT NULL
        AND REFERENCED_TABLE_NAME <> TABLE_NAME
      GROUP BY TABLE_NAME
    ) fk ON fk.TABLE_NAME = q.table_name
    ORDER BY
      IF(q.op_type = 'DELETE', 1, 0) ASC,
      IF(q.op_type = 'DELETE', -COALESCE(fk.fk_deps, 0), COALESCE(fk.fk_deps, 0)) ASC,
      q.table_name ASC,
      q.entity_pk ASC;

  DECLARE cur_other_tables CURSOR FOR
    SELECT table_name
      FROM tables_reg
     WHERE db_name = v_db_name
       AND table_name <> v_table_name
     ORDER BY table_name ASC;

  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done_tables = 1;

  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    DROP TEMPORARY TABLE IF EXISTS tmp_reconstructed_state;
    DROP TEMPORARY TABLE IF EXISTS tmp_src_lineage;
    DROP TEMPORARY TABLE IF EXISTS tmp_tgt_lineage;
    DROP TEMPORARY TABLE IF EXISTS tmp_base_state;
    DROP TEMPORARY TABLE IF EXISTS tmp_src_state;
    DROP TEMPORARY TABLE IF EXISTS tmp_tgt_state;
    DROP TEMPORARY TABLE IF EXISTS tmp_all_pks;
    DROP TEMPORARY TABLE IF EXISTS tmp_3way_diff;
    DROP TEMPORARY TABLE IF EXISTS tmp_merge_queue;
    DROP TEMPORARY TABLE IF EXISTS tmp_conflict_queue;
    RESIGNAL;
  END;

  SET v_db_name = TRIM(COALESCE(p_db_name, ''));
  SET v_table_name = TRIM(COALESCE(p_table_name, ''));
  SET v_source_branch = TRIM(COALESCE(p_source_branch, ''));
  SET v_target_branch = TRIM(COALESCE(p_target_branch, ''));

  IF v_source_branch = v_target_branch THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Source and target branches must be different';
  END IF;

  IF v_table_name <> '' THEN
    SELECT COUNT(*)
      INTO v_registered
      FROM tables_reg
     WHERE db_name = v_db_name
       AND table_name = v_table_name;

    IF v_registered = 0 THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'Target table is not registered in temporal';
    END IF;
  END IF;

  SELECT status
    INTO v_src_status
    FROM branches
   WHERE db_name = v_db_name
     AND branch_id = v_source_branch;

  IF v_src_status IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Source branch does not exist for target database';
  END IF;

  IF v_src_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Source branch must be ACTIVE to merge';
  END IF;

  SELECT status
    INTO v_tgt_status
    FROM branches
   WHERE db_name = v_db_name
     AND branch_id = v_target_branch;

  IF v_tgt_status IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target branch does not exist for target database';
  END IF;

  IF v_tgt_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target branch must be ACTIVE to receive a merge';
  END IF;

  SET v_actor = COALESCE(
    NULLIF(TRIM(p_acted_by), ''),
    NULLIF(@actor, ''),
    CURRENT_USER()
  );

  -- Check if there are already unresolved OPEN conflicts for this merge scope
  SELECT COUNT(*)
    INTO v_open_conflicts
    FROM conflicts
   WHERE db_name = v_db_name
     AND (v_table_name = '' OR table_name = v_table_name)
     AND source_branch = v_source_branch
     AND target_branch = v_target_branch
     AND status = 'OPEN';

  IF v_open_conflicts > 0 THEN
    SELECT
      'CONFLICT'              AS merge_status,
      v_db_name               AS db_name,
      NULLIF(v_table_name,'') AS table_name,
      v_source_branch         AS source_branch,
      v_target_branch         AS target_branch,
      v_open_conflicts        AS conflict_count,
      0                       AS rows_merged,
      NULL                    AS base_timestamp;
  ELSE
    DROP TEMPORARY TABLE IF EXISTS tmp_merge_queue;
    CREATE TEMPORARY TABLE tmp_merge_queue (
      table_name VARCHAR(64)                      NOT NULL,
      entity_pk  VARCHAR(128)                     NOT NULL,
      row_data   JSON                             NOT NULL,
      op_type    ENUM('INSERT', 'UPDATE', 'DELETE') NOT NULL,
      PRIMARY KEY (table_name, entity_pk)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

    DROP TEMPORARY TABLE IF EXISTS tmp_conflict_queue;
    CREATE TEMPORARY TABLE tmp_conflict_queue (
      table_name      VARCHAR(64)  NOT NULL,
      entity_pk       VARCHAR(128) NOT NULL,
      base_snapshot   JSON         NULL,
      source_snapshot JSON         NULL,
      target_snapshot JSON         NULL,
      PRIMARY KEY (table_name, entity_pk)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

    SET v_done_tables = 0;
    OPEN cur_merge_tables;
    merge_scan_loop: LOOP
      FETCH cur_merge_tables INTO v_cur_table;
      IF v_done_tables = 1 THEN
        LEAVE merge_scan_loop;
      END IF;

      CALL _sp_3way_diff(
        v_db_name,
        v_cur_table,
        v_source_branch,
        v_target_branch,
        v_lca_branch,
        v_base_ts
      );

      INSERT INTO tmp_conflict_queue (
        table_name,
        entity_pk,
        base_snapshot,
        source_snapshot,
        target_snapshot
      )
      SELECT
        v_cur_table,
        d.entity_pk,
        d.base_snapshot,
        d.source_snapshot,
        d.target_snapshot
      FROM tmp_3way_diff d
      WHERE d.diff_status = 'CONFLICT'
        AND NOT EXISTS (
          SELECT 1
            FROM conflicts mc
           WHERE mc.db_name = v_db_name
             AND mc.table_name = v_cur_table
             AND mc.source_branch = v_source_branch
             AND mc.target_branch = v_target_branch
             AND mc.entity_pk = d.entity_pk
             AND mc.status = 'RESOLVED'
             AND mc.resolved_at >= COALESCE(d.src_valid_from, '1970-01-01 00:00:00.000000')
             AND mc.resolved_at >= COALESCE(d.tgt_valid_from, '1970-01-01 00:00:00.000000')
        );

      INSERT INTO tmp_merge_queue (table_name, entity_pk, row_data, op_type)
      SELECT
        v_cur_table,
        d.entity_pk,
        COALESCE(d.source_snapshot, d.target_snapshot, d.base_snapshot),
        CASE
          WHEN d.src_present = 0 THEN 'DELETE'
          WHEN d.tgt_present = 0 THEN 'INSERT'
          ELSE 'UPDATE'
        END
      FROM tmp_3way_diff d
      WHERE d.diff_status IN ('ADDED', 'MODIFIED', 'DELETED')
         OR (
           d.diff_status = 'CONFLICT'
           AND EXISTS (
             SELECT 1
               FROM conflicts mc
              WHERE mc.db_name = v_db_name
                AND mc.table_name = v_cur_table
                AND mc.source_branch = v_source_branch
                AND mc.target_branch = v_target_branch
                AND mc.entity_pk = d.entity_pk
                AND mc.status = 'RESOLVED'
                AND mc.resolution_choice = 'SOURCE'
                AND mc.resolved_at >= COALESCE(d.src_valid_from, '1970-01-01 00:00:00.000000')
                AND mc.resolved_at >= COALESCE(d.tgt_valid_from, '1970-01-01 00:00:00.000000')
           )
         );

      DROP TEMPORARY TABLE IF EXISTS tmp_3way_diff;
    END LOOP;
    CLOSE cur_merge_tables;

    SELECT COUNT(*) INTO v_new_conflicts FROM tmp_conflict_queue;

    IF v_new_conflicts > 0 THEN
      -- Stage detected conflicts transactionally; leave ledger untouched
      START TRANSACTION;

      INSERT INTO conflicts (
        db_name,
        table_name,
        source_branch,
        target_branch,
        entity_pk,
        base_snapshot,
        source_snapshot,
        target_snapshot,
        status
      )
      SELECT
        v_db_name,
        table_name,
        v_source_branch,
        v_target_branch,
        entity_pk,
        base_snapshot,
        source_snapshot,
        target_snapshot,
        'OPEN'
      FROM tmp_conflict_queue;

      COMMIT;

      DROP TEMPORARY TABLE IF EXISTS tmp_merge_queue;
      DROP TEMPORARY TABLE IF EXISTS tmp_conflict_queue;

      SELECT
        'CONFLICT'              AS merge_status,
        v_db_name               AS db_name,
        NULLIF(v_table_name,'') AS table_name,
        v_source_branch         AS source_branch,
        v_target_branch         AS target_branch,
        v_new_conflicts         AS conflict_count,
        0                       AS rows_merged,
        v_base_ts               AS base_timestamp;
    ELSE
      -- Clean merge inside explicit transaction with FOR UPDATE locks
      START TRANSACTION;

      SELECT COUNT(*)
        INTO v_lock_count
        FROM branches
       WHERE db_name = v_db_name
         AND branch_id IN ('main', v_source_branch, v_target_branch)
       ORDER BY branch_id ASC
         FOR UPDATE;

      INSERT INTO ledger (
        db_name,
        table_name,
        entity_pk,
        branch_id,
        row_data,
        op_type,
        acted_by
      )
      SELECT
        v_db_name,
        q.table_name,
        q.entity_pk,
        v_target_branch,
        q.row_data,
        q.op_type,
        v_actor
      FROM tmp_merge_queue q;

      SET v_rows_merged = ROW_COUNT();

      IF v_target_branch = 'main' AND v_rows_merged > 0 THEN
        SET v_done_tables = 0;
        OPEN cur_merge_sync;
        sync_loop: LOOP
          FETCH cur_merge_sync INTO v_cur_table, v_sync_pk, v_sync_op, v_sync_row;
          IF v_done_tables = 1 THEN
            LEAVE sync_loop;
          END IF;
          CALL _sp_sync_live_row(v_db_name, v_cur_table, v_sync_pk, v_sync_op, v_sync_row);
        END LOOP;
        CLOSE cur_merge_sync;
      END IF;

      DROP TEMPORARY TABLE IF EXISTS tmp_merge_queue;
      DROP TEMPORARY TABLE IF EXISTS tmp_conflict_queue;

      -- Mark source_branch MERGED when whole-DB merged or no other table has pending source changes
      IF v_source_branch <> 'main' THEN
        SET v_pending_other = 0;

        IF v_table_name <> '' THEN
          SET v_done_tables = 0;
          OPEN cur_other_tables;
          other_loop: LOOP
            FETCH cur_other_tables INTO v_cur_table;
            IF v_done_tables = 1 THEN
              LEAVE other_loop;
            END IF;

            CALL _sp_3way_diff(
              v_db_name,
              v_cur_table,
              v_source_branch,
              v_target_branch,
              v_other_lca,
              v_other_base_ts
            );

            SELECT COUNT(*)
              INTO v_other_pending
              FROM tmp_3way_diff d
             WHERE d.diff_status IN ('ADDED', 'MODIFIED', 'DELETED')
                OR (
                  d.diff_status = 'CONFLICT'
                  AND NOT EXISTS (
                    SELECT 1
                      FROM conflicts mc
                     WHERE mc.db_name = v_db_name
                       AND mc.table_name = v_cur_table
                       AND mc.source_branch = v_source_branch
                       AND mc.target_branch = v_target_branch
                       AND mc.entity_pk = d.entity_pk
                       AND mc.status = 'RESOLVED'
                       AND mc.resolution_choice IN ('TARGET', 'MANUAL')
                       AND mc.resolved_at >= COALESCE(d.src_valid_from, '1970-01-01 00:00:00.000000')
                       AND mc.resolved_at >= COALESCE(d.tgt_valid_from, '1970-01-01 00:00:00.000000')
                  )
                );

            DROP TEMPORARY TABLE IF EXISTS tmp_3way_diff;

            IF v_other_pending > 0 THEN
              SET v_pending_other = 1;
              LEAVE other_loop;
            END IF;
          END LOOP;
          CLOSE cur_other_tables;
        END IF;

        IF v_pending_other = 0 THEN
          UPDATE branches
             SET status = 'MERGED'
           WHERE db_name = v_db_name
             AND branch_id = v_source_branch;
        END IF;
      END IF;

      COMMIT;

      SELECT
        'MERGED'                AS merge_status,
        v_db_name               AS db_name,
        NULLIF(v_table_name,'') AS table_name,
        v_source_branch         AS source_branch,
        v_target_branch         AS target_branch,
        0                       AS conflict_count,
        v_rows_merged           AS rows_merged,
        v_base_ts               AS base_timestamp;
    END IF;
  END IF;
END //

-- ----------------------------------------------------------------------------
-- 3. sp_conflicts: inspect staged or resolved merge conflicts
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_conflicts(
  IN p_db_name    VARCHAR(64),
  IN p_table_name VARCHAR(64),
  IN p_status     VARCHAR(16)
)
BEGIN
  DECLARE v_db_name VARCHAR(64);
  DECLARE v_table_name VARCHAR(64);
  DECLARE v_status VARCHAR(16);

  SET v_db_name = NULLIF(TRIM(COALESCE(p_db_name, '')), '');
  SET v_table_name = NULLIF(TRIM(COALESCE(p_table_name, '')), '');
  SET v_status = NULLIF(TRIM(COALESCE(p_status, '')), '');

  SELECT
    conflict_id,
    db_name,
    table_name,
    source_branch,
    target_branch,
    entity_pk,
    base_snapshot,
    source_snapshot,
    target_snapshot,
    status,
    resolution_choice,
    detected_at,
    resolved_at
  FROM conflicts
  WHERE (v_db_name IS NULL OR db_name = v_db_name)
    AND (v_table_name IS NULL OR table_name = v_table_name)
    AND (v_status IS NULL OR status = v_status)
  ORDER BY detected_at DESC, conflict_id DESC;
END //

-- ----------------------------------------------------------------------------
-- 4. sp_resolve: resolve an OPEN merge conflict (SOURCE/TARGET/MANUAL)
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_resolve(
  IN p_conflict_id       BIGINT,
  IN p_resolution_choice ENUM('SOURCE', 'TARGET', 'MANUAL'),
  IN p_manual_snapshot   JSON,
  IN p_acted_by          VARCHAR(120)
)
BEGIN
  DECLARE v_db_name VARCHAR(64) DEFAULT NULL;
  DECLARE v_table_name VARCHAR(64) DEFAULT NULL;
  DECLARE v_target_branch VARCHAR(64) DEFAULT NULL;
  DECLARE v_entity_pk VARCHAR(128) DEFAULT NULL;
  DECLARE v_target_snapshot JSON DEFAULT NULL;
  DECLARE v_status VARCHAR(16) DEFAULT NULL;
  DECLARE v_actor VARCHAR(120);
  DECLARE v_now DATETIME(6);

  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    RESIGNAL;
  END;

  SET v_actor = COALESCE(
    NULLIF(TRIM(p_acted_by), ''),
    NULLIF(@actor, ''),
    CURRENT_USER()
  );

  START TRANSACTION;

  SELECT
    db_name,
    table_name,
    target_branch,
    entity_pk,
    target_snapshot,
    status
    INTO
    v_db_name,
    v_table_name,
    v_target_branch,
    v_entity_pk,
    v_target_snapshot,
    v_status
    FROM conflicts
   WHERE conflict_id = p_conflict_id
     FOR UPDATE;

  IF v_status IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Conflict ID does not exist';
  END IF;

  IF v_status <> 'OPEN' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Conflict is already RESOLVED';
  END IF;

  IF p_resolution_choice = 'MANUAL' AND p_manual_snapshot IS NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'p_manual_snapshot is required when resolution_choice is MANUAL';
  END IF;

  SET v_now = CURRENT_TIMESTAMP(6);

  IF p_resolution_choice = 'MANUAL' THEN
    INSERT INTO ledger (
      db_name,
      table_name,
      entity_pk,
      branch_id,
      row_data,
      op_type,
      acted_by,
      valid_from
    ) VALUES (
      v_db_name,
      v_table_name,
      v_entity_pk,
      v_target_branch,
      p_manual_snapshot,
      IF(v_target_snapshot IS NULL, 'INSERT', 'UPDATE'),
      v_actor,
      v_now
    );

    IF v_target_branch = 'main' THEN
      CALL _sp_sync_live_row(
        v_db_name,
        v_table_name,
        v_entity_pk,
        IF(v_target_snapshot IS NULL, 'INSERT', 'UPDATE'),
        p_manual_snapshot
      );
    END IF;
  END IF;

  UPDATE conflicts
     SET status = 'RESOLVED',
         resolution_choice = p_resolution_choice,
         resolved_at = v_now
   WHERE conflict_id = p_conflict_id;

  COMMIT;

  SELECT
    conflict_id,
    db_name,
    table_name,
    source_branch,
    target_branch,
    entity_pk,
    base_snapshot,
    source_snapshot,
    target_snapshot,
    status,
    resolution_choice,
    detected_at,
    resolved_at
  FROM conflicts
  WHERE conflict_id = p_conflict_id;
END //

DELIMITER ;

-- ============================================================================
-- Reusable Temporal Engine: Branch Management Stored Procedures
-- Target: temporal_engine (MySQL 8.0+ InnoDB)
-- Owner: Farhan
-- ============================================================================

USE temporal_engine;

DROP PROCEDURE IF EXISTS sp_create_branch;
DROP PROCEDURE IF EXISTS sp_list_branches;
DROP PROCEDURE IF EXISTS sp_get_branch;
DROP PROCEDURE IF EXISTS sp_close_branch;
DROP PROCEDURE IF EXISTS sp_record_branch_change;

DELIMITER //

-- ----------------------------------------------------------------------------
-- 1. sp_create_branch: create a lightweight branch off an active parent branch
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_create_branch(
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
    NULLIF(@temporal_actor, ''),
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
-- 2. sp_list_branches: list branches for a database (or all if NULL/empty)
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_list_branches(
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
-- 3. sp_get_branch: fetch metadata for a single branch
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_get_branch(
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
-- 4. sp_close_branch: mark a non-main branch as CLOSED
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_close_branch(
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
-- 5. sp_record_branch_change: append an isolated delta onto an ACTIVE branch
--    without mutating the live target table on main
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_record_branch_change(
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
    FROM registered_tables
   WHERE db_name = v_db_name
     AND table_name = v_table_name;

  IF v_registered = 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Target table is not registered in temporal_engine';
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
        FROM audit_ledger al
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
    NULLIF(@temporal_actor, ''),
    CURRENT_USER()
  );

  INSERT INTO audit_ledger (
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
  FROM audit_ledger
  WHERE ledger_id = LAST_INSERT_ID();
END //

DELIMITER ;

-- ============================================================================
-- Reusable Temporal Engine: Audit Ledger Triggers & Hash-Chain Verification
-- Target: temporal_engine (MySQL 8.0+ InnoDB)
-- ============================================================================

USE temporal_engine;

DROP TRIGGER IF EXISTS trg_ledger_before_insert;
DROP TRIGGER IF EXISTS trg_ledger_block_update;
DROP TRIGGER IF EXISTS trg_ledger_block_delete;
DROP PROCEDURE IF EXISTS sp_verify_audit_chain;

DELIMITER //

-- ----------------------------------------------------------------------------
-- 1. trg_ledger_before_insert: per-database SHA-256 hash chain
-- ----------------------------------------------------------------------------
CREATE TRIGGER trg_ledger_before_insert
BEFORE INSERT ON audit_ledger
FOR EACH ROW
BEGIN
  DECLARE v_prev_hash CHAR(64) DEFAULT REPEAT('0', 64);
  DECLARE v_lock_branch VARCHAR(64) DEFAULT NULL;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_prev_hash = REPEAT('0', 64);

  -- Serialize hash-chain appends per database without locking audit_ledger itself (Error 1442)
  SELECT branch_id
    INTO v_lock_branch
    FROM branches
   WHERE db_name = NEW.db_name
     AND branch_id = 'main'
   FOR UPDATE;

  IF NEW.valid_from IS NULL THEN
    SET NEW.valid_from = CURRENT_TIMESTAMP(6);
  END IF;

  IF NEW.acted_by IS NULL OR NEW.acted_by = '' THEN
    SET NEW.acted_by = COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER());
  END IF;

  SELECT row_hash
    INTO v_prev_hash
    FROM audit_ledger
   WHERE db_name = NEW.db_name
   ORDER BY ledger_id DESC
   LIMIT 1;

  SET NEW.prev_row_hash = v_prev_hash;

  SET NEW.row_hash = SHA2(
    CONCAT_WS(
      '|',
      v_prev_hash,
      NEW.db_name,
      NEW.table_name,
      NEW.entity_pk,
      NEW.branch_id,
      CAST(NEW.row_data AS CHAR CHARACTER SET utf8mb4),
      NEW.op_type,
      NEW.acted_by,
      DATE_FORMAT(NEW.valid_from, '%Y-%m-%d %H:%i:%s.%f')
    ),
    256
  );
END //

-- ----------------------------------------------------------------------------
-- 2. trg_ledger_block_update: enforce append-only immutability
-- ----------------------------------------------------------------------------
CREATE TRIGGER trg_ledger_block_update
BEFORE UPDATE ON audit_ledger
FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'audit_ledger is append-only: UPDATE is forbidden';
END //

-- ----------------------------------------------------------------------------
-- 3. trg_ledger_block_delete: enforce append-only immutability
-- ----------------------------------------------------------------------------
CREATE TRIGGER trg_ledger_block_delete
BEFORE DELETE ON audit_ledger
FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'audit_ledger is append-only: DELETE is forbidden';
END //

-- ----------------------------------------------------------------------------
-- 4. sp_verify_audit_chain: verify hash chain for a given database
-- ----------------------------------------------------------------------------
CREATE PROCEDURE sp_verify_audit_chain(
  IN p_db_name VARCHAR(64)
)
BEGIN
  DECLARE v_done INT DEFAULT 0;
  DECLARE v_ledger_id BIGINT;
  DECLARE v_table_name VARCHAR(64);
  DECLARE v_entity_pk VARCHAR(128);
  DECLARE v_branch_id VARCHAR(64);
  DECLARE v_row_data JSON;
  DECLARE v_op_type ENUM('INSERT', 'UPDATE', 'DELETE');
  DECLARE v_acted_by VARCHAR(120);
  DECLARE v_valid_from DATETIME(6);
  DECLARE v_prev_row_hash CHAR(64);
  DECLARE v_row_hash CHAR(64);

  DECLARE v_expected_prev CHAR(64) DEFAULT REPEAT('0', 64);
  DECLARE v_recomputed_hash CHAR(64);
  DECLARE v_rows_checked BIGINT DEFAULT 0;
  DECLARE v_chain_status VARCHAR(16) DEFAULT 'VALID';
  DECLARE v_first_corrupted_id BIGINT DEFAULT NULL;
  DECLARE v_details VARCHAR(255) DEFAULT 'All ledger records verified.';

  DECLARE cur_ledger CURSOR FOR
    SELECT
      ledger_id,
      table_name,
      entity_pk,
      branch_id,
      row_data,
      op_type,
      acted_by,
      valid_from,
      prev_row_hash,
      row_hash
    FROM audit_ledger
    WHERE db_name = p_db_name
    ORDER BY ledger_id ASC;

  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = 1;

  OPEN cur_ledger;

  read_loop: LOOP
    FETCH cur_ledger INTO
      v_ledger_id,
      v_table_name,
      v_entity_pk,
      v_branch_id,
      v_row_data,
      v_op_type,
      v_acted_by,
      v_valid_from,
      v_prev_row_hash,
      v_row_hash;

    IF v_done = 1 THEN
      LEAVE read_loop;
    END IF;

    SET v_rows_checked = v_rows_checked + 1;

    IF v_prev_row_hash <> v_expected_prev THEN
      SET v_chain_status = 'TAMPERED';
      SET v_first_corrupted_id = v_ledger_id;
      SET v_details = CONCAT('prev_row_hash mismatch at ledger_id=', v_ledger_id);
      LEAVE read_loop;
    END IF;

    SET v_recomputed_hash = SHA2(
      CONCAT_WS(
        '|',
        v_expected_prev,
        p_db_name,
        v_table_name,
        v_entity_pk,
        v_branch_id,
        CAST(v_row_data AS CHAR CHARACTER SET utf8mb4),
        v_op_type,
        v_acted_by,
        DATE_FORMAT(v_valid_from, '%Y-%m-%d %H:%i:%s.%f')
      ),
      256
    );

    IF v_row_hash <> v_recomputed_hash THEN
      SET v_chain_status = 'TAMPERED';
      SET v_first_corrupted_id = v_ledger_id;
      SET v_details = CONCAT('row_hash mismatch at ledger_id=', v_ledger_id);
      LEAVE read_loop;
    END IF;

    SET v_expected_prev = v_row_hash;
  END LOOP;

  CLOSE cur_ledger;

  SELECT
    p_db_name AS db_name,
    v_chain_status AS chain_status,
    v_rows_checked AS rows_checked,
    v_first_corrupted_id AS first_corrupted_ledger_id,
    v_details AS details;
END //

DELIMITER ;

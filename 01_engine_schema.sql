-- ============================================================================
-- Reusable Temporal Time-Travel & Cryptographic Audit Engine Schema
-- Dialect: MySQL 8.0+ (InnoDB)
-- ============================================================================

CREATE DATABASE IF NOT EXISTS temporal_engine
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE temporal_engine;

-- ----------------------------------------------------------------------------
-- 1. registered_tables
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS registered_tables (
  db_name       VARCHAR(64) NOT NULL,
  table_name    VARCHAR(64) NOT NULL,
  pk_column     VARCHAR(64) NOT NULL,
  registered_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (db_name, table_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ----------------------------------------------------------------------------
-- 2. branches
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS branches (
  db_name          VARCHAR(64)                        NOT NULL,
  branch_id        VARCHAR(64)                        NOT NULL,
  parent_branch_id VARCHAR(64)                        NULL,
  base_timestamp   DATETIME(6)                        NOT NULL,
  status           ENUM('ACTIVE', 'MERGED', 'CLOSED') NOT NULL DEFAULT 'ACTIVE',
  created_by       VARCHAR(120)                       NULL,
  created_at       DATETIME(6)                        NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (db_name, branch_id),
  INDEX idx_branches_parent (db_name, parent_branch_id),
  CONSTRAINT fk_engine_branches_parent
    FOREIGN KEY (db_name, parent_branch_id) REFERENCES branches (db_name, branch_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ----------------------------------------------------------------------------
-- 3. audit_ledger (strictly append-only)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_ledger (
  ledger_id     BIGINT                             NOT NULL AUTO_INCREMENT,
  db_name       VARCHAR(64)                        NOT NULL,
  table_name    VARCHAR(64)                        NOT NULL,
  entity_pk     VARCHAR(128)                       NOT NULL,
  branch_id     VARCHAR(64)                        NOT NULL,
  row_data      JSON                               NOT NULL,
  op_type       ENUM('INSERT', 'UPDATE', 'DELETE') NOT NULL,
  acted_by      VARCHAR(120)                       NOT NULL DEFAULT '',
  valid_from    DATETIME(6)                        NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  prev_row_hash CHAR(64)                           NOT NULL DEFAULT '',
  row_hash      CHAR(64)                           NOT NULL DEFAULT '',
  PRIMARY KEY (ledger_id),
  INDEX idx_ledger_chain (db_name, ledger_id DESC),
  INDEX idx_ledger_lookup (db_name, table_name, branch_id, entity_pk, valid_from DESC, ledger_id DESC),
  INDEX idx_ledger_time (db_name, table_name, branch_id, valid_from, ledger_id),
  CONSTRAINT fk_ledger_branch
    FOREIGN KEY (db_name, branch_id) REFERENCES branches (db_name, branch_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ----------------------------------------------------------------------------
-- 4. merge_conflicts
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS merge_conflicts (
  conflict_id       BIGINT                             NOT NULL AUTO_INCREMENT,
  db_name           VARCHAR(64)                        NOT NULL,
  table_name        VARCHAR(64)                        NOT NULL,
  source_branch     VARCHAR(64)                        NOT NULL,
  target_branch     VARCHAR(64)                        NOT NULL,
  entity_pk         VARCHAR(128)                       NOT NULL,
  base_snapshot     JSON                               NULL,
  source_snapshot   JSON                               NULL,
  target_snapshot   JSON                               NULL,
  status            ENUM('OPEN', 'RESOLVED')           NOT NULL DEFAULT 'OPEN',
  resolution_choice ENUM('SOURCE', 'TARGET', 'MANUAL') NULL,
  detected_at       DATETIME(6)                        NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  resolved_at       DATETIME(6)                        NULL,
  PRIMARY KEY (conflict_id),
  INDEX idx_engine_conflicts_lookup (db_name, table_name, source_branch, target_branch, status),
  INDEX idx_engine_conflicts_target (db_name, target_branch),
  CONSTRAINT fk_engine_conflicts_source
    FOREIGN KEY (db_name, source_branch) REFERENCES branches (db_name, branch_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_engine_conflicts_target
    FOREIGN KEY (db_name, target_branch) REFERENCES branches (db_name, branch_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ----------------------------------------------------------------------------
-- 5. v_audit_timeline
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_audit_timeline AS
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
  LEAD(valid_from, 1, CAST('9999-12-31 23:59:59.999999' AS DATETIME(6)))
    OVER (PARTITION BY db_name, table_name, branch_id, entity_pk ORDER BY valid_from ASC, ledger_id ASC) AS valid_to,
  prev_row_hash,
  row_hash
FROM audit_ledger;

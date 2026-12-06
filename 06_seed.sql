-- ============================================================================
-- Seed Data & Showcase Databases for Temporal Engine
-- Author: Gowtham
-- Dialect: MySQL 8.0+ (InnoDB)
-- ============================================================================
-- Creates two clean target databases with ZERO temporal/audit columns:
--   1. rx_audit_db       (Primary Medical Compliance Showcase)
--   2. demo_inventory_db (Reusability Proof Across Unrelated Domain)
-- Attaches temporal_engine audit triggers and seeds a multi-step timeline
-- (INSERT -> UPDATE -> DELETE + branch baseline) for immediate verification.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- 1. Primary Showcase Domain: rx_audit_db
-- ----------------------------------------------------------------------------
CREATE DATABASE IF NOT EXISTS rx_audit_db
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE rx_audit_db;

CREATE TABLE IF NOT EXISTS patients (
  patient_id    INT          NOT NULL AUTO_INCREMENT,
  full_name     VARCHAR(120) NOT NULL,
  date_of_birth DATE         NOT NULL,
  allergies     VARCHAR(255) NULL,
  PRIMARY KEY (patient_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS doctors (
  doctor_id  INT          NOT NULL AUTO_INCREMENT,
  full_name  VARCHAR(120) NOT NULL,
  license_no VARCHAR(64)  NOT NULL,
  specialty  VARCHAR(100) NOT NULL,
  PRIMARY KEY (doctor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS prescriptions (
  prescription_id INT          NOT NULL AUTO_INCREMENT,
  patient_id      INT          NOT NULL,
  doctor_id       INT          NOT NULL,
  drug_name       VARCHAR(120) NOT NULL,
  dosage          VARCHAR(60)  NOT NULL,
  frequency       VARCHAR(80)  NOT NULL,
  status          VARCHAR(32)  NOT NULL DEFAULT 'ACTIVE',
  notes           VARCHAR(255) NULL,
  PRIMARY KEY (prescription_id),
  CONSTRAINT fk_rx_patient FOREIGN KEY (patient_id) REFERENCES patients (patient_id),
  CONSTRAINT fk_rx_doctor  FOREIGN KEY (doctor_id)  REFERENCES doctors (doctor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ----------------------------------------------------------------------------
-- 2. Reusability Proof Domain: demo_inventory_db
-- ----------------------------------------------------------------------------
CREATE DATABASE IF NOT EXISTS demo_inventory_db
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE demo_inventory_db;

CREATE TABLE IF NOT EXISTS warehouses (
  warehouse_id INT          NOT NULL AUTO_INCREMENT,
  code         VARCHAR(32)  NOT NULL,
  location     VARCHAR(120) NOT NULL,
  PRIMARY KEY (warehouse_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS items (
  item_id      INT            NOT NULL AUTO_INCREMENT,
  warehouse_id INT            NOT NULL,
  sku          VARCHAR(32)    NOT NULL,
  item_name    VARCHAR(120)   NOT NULL,
  stock        INT            NOT NULL,
  unit_price   DECIMAL(10, 2) NOT NULL,
  PRIMARY KEY (item_id),
  CONSTRAINT fk_items_warehouse FOREIGN KEY (warehouse_id) REFERENCES warehouses (warehouse_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ----------------------------------------------------------------------------
-- 3. Initialize Databases & Register Tables in temporal_engine
-- ----------------------------------------------------------------------------
CALL temporal_engine.sp_init_database('rx_audit_db');
CALL temporal_engine.sp_init_database('demo_inventory_db');

INSERT INTO temporal_engine.registered_tables (db_name, table_name, pk_column)
VALUES
  ('rx_audit_db', 'patients', 'patient_id'),
  ('rx_audit_db', 'doctors', 'doctor_id'),
  ('rx_audit_db', 'prescriptions', 'prescription_id'),
  ('demo_inventory_db', 'warehouses', 'warehouse_id'),
  ('demo_inventory_db', 'items', 'item_id')
ON DUPLICATE KEY UPDATE
  pk_column = VALUES(pk_column);

-- ----------------------------------------------------------------------------
-- 4. Attach Standard temporal_engine Audit Triggers
--    (Matches sp_generate_attach_sql output; idempotent via DROP IF EXISTS)
-- ----------------------------------------------------------------------------
DROP TRIGGER IF EXISTS rx_audit_db.trg_te_ai_patients;
DROP TRIGGER IF EXISTS rx_audit_db.trg_te_au_patients;
DROP TRIGGER IF EXISTS rx_audit_db.trg_te_ad_patients;
DROP TRIGGER IF EXISTS rx_audit_db.trg_te_ai_doctors;
DROP TRIGGER IF EXISTS rx_audit_db.trg_te_au_doctors;
DROP TRIGGER IF EXISTS rx_audit_db.trg_te_ad_doctors;
DROP TRIGGER IF EXISTS rx_audit_db.trg_te_ai_prescriptions;
DROP TRIGGER IF EXISTS rx_audit_db.trg_te_au_prescriptions;
DROP TRIGGER IF EXISTS rx_audit_db.trg_te_ad_prescriptions;

DROP TRIGGER IF EXISTS demo_inventory_db.trg_te_ai_warehouses;
DROP TRIGGER IF EXISTS demo_inventory_db.trg_te_au_warehouses;
DROP TRIGGER IF EXISTS demo_inventory_db.trg_te_ad_warehouses;
DROP TRIGGER IF EXISTS demo_inventory_db.trg_te_ai_items;
DROP TRIGGER IF EXISTS demo_inventory_db.trg_te_au_items;
DROP TRIGGER IF EXISTS demo_inventory_db.trg_te_ad_items;

DELIMITER //

-- rx_audit_db.patients triggers
CREATE TRIGGER rx_audit_db.trg_te_ai_patients
AFTER INSERT ON rx_audit_db.patients
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('rx_audit_db', 'patients', CAST(NEW.patient_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('patient_id', NEW.patient_id, 'full_name', NEW.full_name, 'date_of_birth', NEW.date_of_birth, 'allergies', NEW.allergies), 'INSERT', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

CREATE TRIGGER rx_audit_db.trg_te_au_patients
AFTER UPDATE ON rx_audit_db.patients
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('rx_audit_db', 'patients', CAST(NEW.patient_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('patient_id', NEW.patient_id, 'full_name', NEW.full_name, 'date_of_birth', NEW.date_of_birth, 'allergies', NEW.allergies), 'UPDATE', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

CREATE TRIGGER rx_audit_db.trg_te_ad_patients
AFTER DELETE ON rx_audit_db.patients
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('rx_audit_db', 'patients', CAST(OLD.patient_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('patient_id', OLD.patient_id, 'full_name', OLD.full_name, 'date_of_birth', OLD.date_of_birth, 'allergies', OLD.allergies), 'DELETE', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

-- rx_audit_db.doctors triggers
CREATE TRIGGER rx_audit_db.trg_te_ai_doctors
AFTER INSERT ON rx_audit_db.doctors
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('rx_audit_db', 'doctors', CAST(NEW.doctor_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('doctor_id', NEW.doctor_id, 'full_name', NEW.full_name, 'license_no', NEW.license_no, 'specialty', NEW.specialty), 'INSERT', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

CREATE TRIGGER rx_audit_db.trg_te_au_doctors
AFTER UPDATE ON rx_audit_db.doctors
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('rx_audit_db', 'doctors', CAST(NEW.doctor_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('doctor_id', NEW.doctor_id, 'full_name', NEW.full_name, 'license_no', NEW.license_no, 'specialty', NEW.specialty), 'UPDATE', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

CREATE TRIGGER rx_audit_db.trg_te_ad_doctors
AFTER DELETE ON rx_audit_db.doctors
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('rx_audit_db', 'doctors', CAST(OLD.doctor_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('doctor_id', OLD.doctor_id, 'full_name', OLD.full_name, 'license_no', OLD.license_no, 'specialty', OLD.specialty), 'DELETE', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

-- rx_audit_db.prescriptions triggers
CREATE TRIGGER rx_audit_db.trg_te_ai_prescriptions
AFTER INSERT ON rx_audit_db.prescriptions
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('rx_audit_db', 'prescriptions', CAST(NEW.prescription_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('prescription_id', NEW.prescription_id, 'patient_id', NEW.patient_id, 'doctor_id', NEW.doctor_id, 'drug_name', NEW.drug_name, 'dosage', NEW.dosage, 'frequency', NEW.frequency, 'status', NEW.status, 'notes', NEW.notes), 'INSERT', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

CREATE TRIGGER rx_audit_db.trg_te_au_prescriptions
AFTER UPDATE ON rx_audit_db.prescriptions
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('rx_audit_db', 'prescriptions', CAST(NEW.prescription_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('prescription_id', NEW.prescription_id, 'patient_id', NEW.patient_id, 'doctor_id', NEW.doctor_id, 'drug_name', NEW.drug_name, 'dosage', NEW.dosage, 'frequency', NEW.frequency, 'status', NEW.status, 'notes', NEW.notes), 'UPDATE', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

CREATE TRIGGER rx_audit_db.trg_te_ad_prescriptions
AFTER DELETE ON rx_audit_db.prescriptions
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('rx_audit_db', 'prescriptions', CAST(OLD.prescription_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('prescription_id', OLD.prescription_id, 'patient_id', OLD.patient_id, 'doctor_id', OLD.doctor_id, 'drug_name', OLD.drug_name, 'dosage', OLD.dosage, 'frequency', OLD.frequency, 'status', OLD.status, 'notes', OLD.notes), 'DELETE', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

-- demo_inventory_db.warehouses triggers
CREATE TRIGGER demo_inventory_db.trg_te_ai_warehouses
AFTER INSERT ON demo_inventory_db.warehouses
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('demo_inventory_db', 'warehouses', CAST(NEW.warehouse_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('warehouse_id', NEW.warehouse_id, 'code', NEW.code, 'location', NEW.location), 'INSERT', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

CREATE TRIGGER demo_inventory_db.trg_te_au_warehouses
AFTER UPDATE ON demo_inventory_db.warehouses
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('demo_inventory_db', 'warehouses', CAST(NEW.warehouse_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('warehouse_id', NEW.warehouse_id, 'code', NEW.code, 'location', NEW.location), 'UPDATE', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

CREATE TRIGGER demo_inventory_db.trg_te_ad_warehouses
AFTER DELETE ON demo_inventory_db.warehouses
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('demo_inventory_db', 'warehouses', CAST(OLD.warehouse_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('warehouse_id', OLD.warehouse_id, 'code', OLD.code, 'location', OLD.location), 'DELETE', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

-- demo_inventory_db.items triggers
CREATE TRIGGER demo_inventory_db.trg_te_ai_items
AFTER INSERT ON demo_inventory_db.items
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('demo_inventory_db', 'items', CAST(NEW.item_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('item_id', NEW.item_id, 'warehouse_id', NEW.warehouse_id, 'sku', NEW.sku, 'item_name', NEW.item_name, 'stock', NEW.stock, 'unit_price', NEW.unit_price), 'INSERT', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

CREATE TRIGGER demo_inventory_db.trg_te_au_items
AFTER UPDATE ON demo_inventory_db.items
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('demo_inventory_db', 'items', CAST(NEW.item_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('item_id', NEW.item_id, 'warehouse_id', NEW.warehouse_id, 'sku', NEW.sku, 'item_name', NEW.item_name, 'stock', NEW.stock, 'unit_price', NEW.unit_price), 'UPDATE', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

CREATE TRIGGER demo_inventory_db.trg_te_ad_items
AFTER DELETE ON demo_inventory_db.items
FOR EACH ROW
INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash)
VALUES ('demo_inventory_db', 'items', CAST(OLD.item_id AS CHAR), COALESCE(NULLIF(@temporal_branch, ''), 'main'), JSON_OBJECT('item_id', OLD.item_id, 'warehouse_id', OLD.warehouse_id, 'sku', OLD.sku, 'item_name', OLD.item_name, 'stock', OLD.stock, 'unit_price', OLD.unit_price), 'DELETE', COALESCE(NULLIF(@temporal_actor, ''), CURRENT_USER()), CURRENT_TIMESTAMP(6), '', '') //

DELIMITER ;

-- ----------------------------------------------------------------------------
-- 5. Seed Realistic Multi-Step Temporal History (Idempotent)
-- ----------------------------------------------------------------------------
DROP PROCEDURE IF EXISTS temporal_engine._sp_run_demo_seed;

DELIMITER //

CREATE PROCEDURE temporal_engine._sp_run_demo_seed()
BEGIN
  DECLARE v_rx_count INT DEFAULT 0;
  DECLARE v_inv_count INT DEFAULT 0;

  SELECT COUNT(*) INTO v_rx_count FROM rx_audit_db.patients;
  SELECT COUNT(*) INTO v_inv_count FROM demo_inventory_db.warehouses;

  SET @temporal_branch = 'main';

  IF v_rx_count = 0 THEN
    SET @temporal_actor = 'seed_registrar';
    INSERT INTO rx_audit_db.patients (full_name, date_of_birth, allergies) VALUES
      ('Ananya Sharma',   '1988-04-12', 'Penicillin'),
      ('Vikram Nair',     '1975-09-23', NULL),
      ('Meera Krishnan',  '1994-01-30', 'Sulfa drugs'),
      ('Rohan Deshmukh',  '1962-11-05', 'Aspirin');

    INSERT INTO rx_audit_db.doctors (full_name, license_no, specialty) VALUES
      ('Dr. Kavita Rao',    'MED-IN-4012', 'Internal Medicine'),
      ('Dr. Siddharth Sen', 'MED-IN-7731', 'Cardiology'),
      ('Dr. Priya Menon',   'MED-IN-5589', 'Pulmonology');

    SET @temporal_actor = 'dr_kavita_rao';
    INSERT INTO rx_audit_db.prescriptions (patient_id, doctor_id, drug_name, dosage, frequency, status, notes) VALUES
      (1, 1, 'Azithromycin',  '500mg', 'Once daily for 5 days', 'ACTIVE', 'Avoid beta-lactams due to allergy'),
      (2, 2, 'Atorvastatin',  '20mg',  'Once nightly',          'ACTIVE', 'Baseline lipid panel ordered'),
      (3, 3, 'Budesonide',    '200mcg','Twice daily inhaler',   'ACTIVE', 'Rinse mouth after use'),
      (4, 2, 'Clopidogrel',   '75mg',  'Once daily',            'DRAFT',  'Temporary entry pending ECG review');
  END IF;

  IF v_inv_count = 0 THEN
    SET @temporal_actor = 'inv_manager';
    INSERT INTO demo_inventory_db.warehouses (code, location) VALUES
      ('BLR-CENTRAL', 'Bengaluru Logistics Hub'),
      ('HYD-NORTH',   'Hyderabad Pharma Depot');

    INSERT INTO demo_inventory_db.items (warehouse_id, sku, item_name, stock, unit_price) VALUES
      (1, 'MED-AZI-500', 'Azithromycin 500mg Box',  150, 14.50),
      (1, 'MED-ATO-020', 'Atorvastatin 20mg Strip', 300,  9.25),
      (2, 'DEV-INH-200', 'Budesonide Inhaler 200',   80, 28.00),
      (2, 'TMP-OBS-001', 'Discontinued Sample Pack', 25,  1.00);
  END IF;

  IF v_rx_count = 0 OR v_inv_count = 0 THEN
    -- Separate microsecond timestamps for clean time-travel intervals
    DO SLEEP(0.06);

    IF v_rx_count = 0 THEN
      SET @temporal_actor = 'dr_siddharth_sen';
      UPDATE rx_audit_db.prescriptions
         SET dosage = '40mg',
             notes  = 'Titrated up after follow-up LDL result'
       WHERE drug_name = 'Atorvastatin' AND patient_id = 2;
    END IF;

    IF v_inv_count = 0 THEN
      SET @temporal_actor = 'warehouse_ops';
      UPDATE demo_inventory_db.items
         SET stock = 115
       WHERE sku = 'MED-AZI-500';
    END IF;

    DO SLEEP(0.06);

    -- Create a sample review branch off main at this historical cutover point
    INSERT IGNORE INTO temporal_engine.branches (
      db_name, branch_id, parent_branch_id, base_timestamp, status, created_by
    ) VALUES (
      'rx_audit_db', 'clinical_review', 'main', CURRENT_TIMESTAMP(6), 'ACTIVE', 'dr_kavita_rao'
    );

    DO SLEEP(0.06);

    IF v_rx_count = 0 THEN
      SET @temporal_actor = 'pharmacist_gowtham';
      UPDATE rx_audit_db.prescriptions
         SET status = 'DISPENSED',
             notes  = 'Dispensed 5-day course; patient counselled'
       WHERE drug_name = 'Azithromycin' AND patient_id = 1;

      DELETE FROM rx_audit_db.prescriptions
       WHERE drug_name = 'Clopidogrel' AND patient_id = 4;
    END IF;

    IF v_inv_count = 0 THEN
      SET @temporal_actor = 'warehouse_auditor';
      DELETE FROM demo_inventory_db.items
       WHERE sku = 'TMP-OBS-001';
    END IF;
  END IF;

  SET @temporal_actor  = NULL;
  SET @temporal_branch = NULL;
END //

DELIMITER ;

CALL temporal_engine._sp_run_demo_seed();
DROP PROCEDURE IF EXISTS temporal_engine._sp_run_demo_seed;

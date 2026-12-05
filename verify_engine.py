#!/usr/bin/env python3
"""End-to-end verification suite for the reusable temporal_engine."""

import json
import os
import subprocess
import sys
import threading
import time
import warnings
from pathlib import Path
import mysql.connector
from mysql.connector import errors as mysql_errors


ROOT = Path(__file__).resolve().parent


def load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from .env into os.environ if not already set."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def execute_sql_script(cursor, sql_path: Path) -> None:
    """Execute a MySQL script supporting DELIMITER directives."""
    delimiter = ";"
    buffer = []

    for raw_line in sql_path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        if stripped.upper().startswith("DELIMITER "):
            delimiter = stripped.split(None, 1)[1].strip()
            continue

        buffer.append(raw_line)
        joined = "\n".join(buffer)
        if joined.rstrip().endswith(delimiter):
            stmt = joined.rstrip()[: -len(delimiter)].strip()
            buffer.clear()
            if stmt:
                cursor.execute(stmt)
                while cursor.nextset():
                    pass

    leftover = "\n".join(buffer).strip()
    if leftover:
        cursor.execute(leftover)
        while cursor.nextset():
            pass


def get_connection(database: str | None = None):
    kwargs = {
        "host": os.environ.get("DB_HOST", "localhost"),
        "port": int(os.environ.get("DB_PORT", "3306")),
        "user": os.environ.get("DB_USER", "root"),
        "password": os.environ.get("DB_PASSWORD", ""),
    }
    if database:
        kwargs["database"] = database
    return mysql.connector.connect(**kwargs)


def fetch_proc_rows(cursor) -> list[tuple]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return [r for res in cursor.stored_results() for r in res.fetchall()]


def run_attach(db_name: str, table_name: str, expect_ok: bool = True) -> bool:
    res = subprocess.run(
        [sys.executable, str(ROOT / "attach_table.py"), db_name, table_name],
        capture_output=True,
        text=True,
    )
    if expect_ok:
        if res.returncode == 0:
            print(res.stdout.strip())
            return True
        print(res.stderr.strip(), file=sys.stderr)
        return False
    return res.returncode != 0 and "Traceback" not in res.stderr


def report(label: str, passed: bool, detail: str = "") -> bool:
    status = "PASS" if passed else "FAIL"
    suffix = f" ({detail})" if detail else ""
    print(f"[{status}] {label}{suffix}")
    return passed


def main() -> int:
    load_dotenv(ROOT / ".env")
    all_passed = True

    conn = get_connection()
    conn.autocommit = True
    cur = conn.cursor()

    try:
        # 1. Drop and rebuild temporal_engine
        cur.execute("DROP DATABASE IF EXISTS temporal_engine")
        for sql_file in (
            "01_engine_schema.sql",
            "02_engine_triggers_hash.sql",
            "03_engine_time_travel_attach.sql",
        ):
            execute_sql_script(cur, ROOT / sql_file)
        all_passed &= report("Rebuild temporal_engine from 01-03 SQL scripts", True)

        # 2. Create two unrelated demo databases + edge-case tables
        cur.execute("DROP DATABASE IF EXISTS rx_audit_db")
        cur.execute("CREATE DATABASE rx_audit_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        cur.execute(
            """
            CREATE TABLE rx_audit_db.patients (
              patient_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
              full_name VARCHAR(120) NOT NULL
            ) ENGINE=InnoDB
            """
        )
        cur.execute(
            """
            CREATE TABLE rx_audit_db.doctors (
              doctor_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
              full_name VARCHAR(120) NOT NULL
            ) ENGINE=InnoDB
            """
        )
        cur.execute(
            """
            CREATE TABLE rx_audit_db.prescriptions (
              prescription_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
              patient_id INT NOT NULL,
              doctor_id INT NOT NULL,
              drug_name VARCHAR(120) NOT NULL,
              dosage VARCHAR(60) NOT NULL,
              notes VARCHAR(200) NULL,
              CONSTRAINT fk_rx_pat FOREIGN KEY (patient_id) REFERENCES rx_audit_db.patients(patient_id),
              CONSTRAINT fk_rx_doc FOREIGN KEY (doctor_id) REFERENCES rx_audit_db.doctors(doctor_id)
            ) ENGINE=InnoDB
            """
        )

        long_tbl = "very_long_table_name_for_testing_mysql_64_char_identifier_limit"
        cur.execute("DROP DATABASE IF EXISTS demo_inventory_db")
        cur.execute("CREATE DATABASE demo_inventory_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        cur.execute(
            """
            CREATE TABLE demo_inventory_db.items (
              item_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
              sku VARCHAR(32) NOT NULL,
              stock INT NOT NULL
            ) ENGINE=InnoDB
            """
        )
        cur.execute(
            f"""
            CREATE TABLE demo_inventory_db.`{long_tbl}` (
              id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
              label VARCHAR(64) NOT NULL
            ) ENGINE=InnoDB
            """
        )
        cur.execute(
            """
            CREATE TABLE demo_inventory_db.no_pk_table (
              col_a INT NOT NULL
            ) ENGINE=InnoDB
            """
        )
        cur.execute(
            """
            CREATE TABLE demo_inventory_db.composite_pk_table (
              k1 INT NOT NULL,
              k2 INT NOT NULL,
              PRIMARY KEY (k1, k2)
            ) ENGINE=InnoDB
            """
        )
        all_passed &= report("Create demo databases rx_audit_db & demo_inventory_db", True)

        # 3. Attach triggers via attach_table.py (positive & negative cases)
        all_passed &= report(
            "Attach triggers to rx_audit_db.prescriptions",
            run_attach("rx_audit_db", "prescriptions", expect_ok=True),
        )
        all_passed &= report(
            "Attach triggers to demo_inventory_db.items",
            run_attach("demo_inventory_db", "items", expect_ok=True),
        )
        all_passed &= report(
            "Attach triggers to >54-char table name",
            run_attach("demo_inventory_db", long_tbl, expect_ok=True),
        )
        all_passed &= report(
            "Reject non-existent table cleanly",
            run_attach("demo_inventory_db", "does_not_exist", expect_ok=False),
        )
        all_passed &= report(
            "Reject missing PK table cleanly",
            run_attach("demo_inventory_db", "no_pk_table", expect_ok=False),
        )
        all_passed &= report(
            "Reject composite PK table cleanly",
            run_attach("demo_inventory_db", "composite_pk_table", expect_ok=False),
        )
        all_passed &= report(
            "Reject attaching to temporal_engine itself",
            run_attach("temporal_engine", "audit_ledger", expect_ok=False),
        )

        # 4. Perform INSERT -> UPDATE -> DELETE on both DBs (including NULLs, quotes, empty session vars)
        cur.execute("SET @temporal_actor = 'dr_tarun'")
        cur.execute("SET @temporal_branch = ''")

        cur.execute("INSERT INTO rx_audit_db.patients (full_name) VALUES ('Alice')")
        pat_id = cur.lastrowid
        cur.execute("INSERT INTO rx_audit_db.doctors (full_name) VALUES ('Dr. Bob')")
        doc_id = cur.lastrowid

        cur.execute(
            "INSERT INTO rx_audit_db.prescriptions (patient_id, doctor_id, drug_name, dosage, notes) "
            "VALUES (%s, %s, 'Amoxicillin', '500mg', NULL)",
            (pat_id, doc_id),
        )
        rx_id = cur.lastrowid
        cur.execute("INSERT INTO demo_inventory_db.items (sku, stock) VALUES ('SKU-100', 50)")
        item_id = cur.lastrowid

        time.sleep(0.05)
        cur.execute("SELECT CURRENT_TIMESTAMP(6)")
        t1 = cur.fetchone()[0]

        time.sleep(0.05)
        cur.execute("SET @temporal_actor = ''")
        cur.execute(
            "UPDATE rx_audit_db.prescriptions SET dosage = '875mg', notes = 'O''Reilly & \"quoted\"' WHERE prescription_id = %s",
            (rx_id,),
        )
        cur.execute(
            "UPDATE demo_inventory_db.items SET stock = 35 WHERE item_id = %s",
            (item_id,),
        )

        time.sleep(0.05)
        cur.execute("SELECT CURRENT_TIMESTAMP(6)")
        t2 = cur.fetchone()[0]

        time.sleep(0.05)
        cur.execute("SET @temporal_actor = 'dr_tarun'")
        cur.execute("DELETE FROM rx_audit_db.prescriptions WHERE prescription_id = %s", (rx_id,))
        cur.execute("DELETE FROM demo_inventory_db.items WHERE item_id = %s", (item_id,))

        time.sleep(0.05)
        cur.execute("SELECT CURRENT_TIMESTAMP(6)")
        t3 = cur.fetchone()[0]

        # 5a. Time-travel checks on rx_audit_db.prescriptions
        cur.callproc("temporal_engine.sp_time_travel", ("rx_audit_db", "prescriptions", "main", t1))
        rx_t1 = fetch_proc_rows(cur)
        rx_t1_dosage = json.loads(rx_t1[0][2])["dosage"] if rx_t1 else None
        all_passed &= report(
            "Time-travel rx_audit_db.prescriptions @ t1",
            len(rx_t1) == 1 and rx_t1_dosage == "500mg" and rx_t1[0][4] == "dr_tarun",
            f"dosage={rx_t1_dosage}",
        )

        cur.callproc("temporal_engine.sp_time_travel", ("rx_audit_db", "prescriptions", "main", t2))
        rx_t2 = fetch_proc_rows(cur)
        rx_t2_json = json.loads(rx_t2[0][2]) if rx_t2 else {}
        all_passed &= report(
            "Time-travel rx_audit_db.prescriptions @ t2 (with empty @temporal_actor fallback & quotes)",
            len(rx_t2) == 1 and rx_t2_json.get("dosage") == "875mg" and rx_t2[0][4] != "",
            f"dosage={rx_t2_json.get('dosage')}, actor={rx_t2[0][4] if rx_t2 else None}",
        )

        cur.callproc("temporal_engine.sp_time_travel", ("rx_audit_db", "prescriptions", "main", t3))
        rx_t3 = fetch_proc_rows(cur)
        all_passed &= report(
            "Time-travel rx_audit_db.prescriptions @ t3 (post-DELETE)",
            len(rx_t3) == 0,
            f"rows={len(rx_t3)}",
        )

        # 5b. sp_record_timeline check
        cur.callproc("temporal_engine.sp_record_timeline", ("rx_audit_db", "prescriptions", str(rx_id), "main"))
        tl = fetch_proc_rows(cur)
        all_passed &= report(
            "sp_record_timeline returns 3 half-open intervals",
            len(tl) == 3 and tl[0][9] == tl[1][8] and tl[1][9] == tl[2][8] and str(tl[2][9]).startswith("9999-12-31"),
            f"intervals={len(tl)}",
        )

        # 5c. Multi-branch recursive lineage time-travel test
        cur.execute(
            "INSERT INTO rx_audit_db.prescriptions (patient_id, doctor_id, drug_name, dosage, notes) "
            "VALUES (%s, %s, 'Ibuprofen', '200mg', 'Base')",
            (pat_id, doc_id),
        )
        rx2_id = cur.lastrowid
        time.sleep(0.05)
        cur.execute("SELECT CURRENT_TIMESTAMP(6)")
        t_branch_a = cur.fetchone()[0]

        cur.execute(
            "INSERT INTO temporal_engine.branches (db_name, branch_id, parent_branch_id, base_timestamp, status, created_by) "
            "VALUES ('rx_audit_db', 'feat_a', 'main', %s, 'ACTIVE', 'dr_tarun')",
            (t_branch_a,),
        )
        time.sleep(0.05)

        # Update on main AFTER feat_a branched (must not leak into feat_a)
        cur.execute("UPDATE rx_audit_db.prescriptions SET dosage = '600mg' WHERE prescription_id = %s", (rx2_id,))
        time.sleep(0.05)

        # Predate branch base_timestamp check
        predate_blocked = False
        try:
            cur.callproc("temporal_engine.sp_time_travel", ("rx_audit_db", "prescriptions", "feat_a", t1))
        except mysql_errors.DatabaseError as err:
            predate_blocked = err.sqlstate == "45000"
        all_passed &= report("sp_time_travel rejects timestamp predating branch base_timestamp", predate_blocked)

        # feat_a @ NOW (NULL target_ts) should still see 200mg, not main's 600mg
        cur.callproc("temporal_engine.sp_time_travel", ("rx_audit_db", "prescriptions", "feat_a", None))
        feat_a_rows = fetch_proc_rows(cur)
        feat_a_dosage = json.loads(feat_a_rows[0][2])["dosage"] if feat_a_rows else None
        all_passed &= report(
            "Multi-branch time-travel isolates feat_a from post-branch main writes",
            len(feat_a_rows) == 1 and feat_a_dosage == "200mg",
            f"dosage={feat_a_dosage}",
        )

        # 5d. Direct audit_ledger INSERT omitting defaulted columns (Farhan merge contract)
        cur.execute(
            "INSERT INTO temporal_engine.audit_ledger (db_name, table_name, entity_pk, branch_id, row_data, op_type) "
            "VALUES ('rx_audit_db', 'prescriptions', %s, 'feat_a', JSON_OBJECT('prescription_id', %s, 'dosage', '400mg'), 'UPDATE')",
            (str(rx2_id), rx2_id),
        )
        all_passed &= report("Direct audit_ledger INSERT omitting defaulted hash/actor columns", True)

        # 5e. Concurrent inserts on demo_inventory_db.items to verify FOR UPDATE hash-chain safety
        conc_errors = []

        def worker(idx: int) -> None:
            w_conn = get_connection("demo_inventory_db")
            w_cur = w_conn.cursor()
            try:
                for j in range(5):
                    w_cur.execute(
                        "INSERT INTO demo_inventory_db.items (sku, stock) VALUES (%s, %s)",
                        (f"CONC-{idx}-{j}", idx * 10 + j),
                    )
                    w_conn.commit()
            except Exception as exc:
                conc_errors.append(str(exc))
            finally:
                w_cur.close()
                w_conn.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        all_passed &= report("Concurrent writes across 4 threads without lock/chain errors", len(conc_errors) == 0, f"errors={conc_errors}")

        # 5f. Hash-chain verification on both DBs
        for db, expected_min_rows in (("rx_audit_db", 6), ("demo_inventory_db", 23)):
            cur.callproc("temporal_engine.sp_verify_audit_chain", (db,))
            rows = fetch_proc_rows(cur)
            ok = len(rows) == 1 and rows[0][1] == "VALID" and rows[0][2] >= expected_min_rows
            all_passed &= report(
                f"sp_verify_audit_chain('{db}')",
                ok,
                f"status={rows[0][1] if rows else None}, rows_checked={rows[0][2] if rows else None}",
            )

        # 5g. Adversarial UPDATE & DELETE on temporal_engine.audit_ledger
        update_blocked = False
        try:
            cur.execute("UPDATE temporal_engine.audit_ledger SET acted_by = 'hacker' WHERE ledger_id = 1")
        except mysql_errors.DatabaseError as err:
            update_blocked = err.sqlstate == "45000"
        all_passed &= report("Block direct UPDATE on temporal_engine.audit_ledger", update_blocked)

        delete_blocked = False
        try:
            cur.execute("DELETE FROM temporal_engine.audit_ledger WHERE ledger_id = 1")
        except mysql_errors.DatabaseError as err:
            delete_blocked = err.sqlstate == "45000"
        all_passed &= report("Block direct DELETE on temporal_engine.audit_ledger", delete_blocked)

    finally:
        cur.close()
        conn.close()

    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

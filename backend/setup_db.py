#!/usr/bin/env python3
"""One-command MySQL 8.0+ setup & seed runner for temporal_engine."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import mysql.connector

BACKEND_DIR = Path(__file__).resolve().parent
ROOT_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import db as db_mod  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize temporal_engine, seed showcase DBs, and optionally run SQL QA.")
    parser.add_argument("--fresh", action="store_true", help="Drop and rebuild temporal_engine, rx_audit_db, demo_inventory_db, qa_temporal_db.")
    parser.add_argument("--with-qa", action="store_true", help="Also execute test_suite.sql after seeding.")
    args = parser.parse_args()

    db_mod.load_dotenv()
    conn = mysql.connector.connect(
        host=os.environ.get("DB_HOST", "localhost"),
        port=int(os.environ.get("DB_PORT", "3306")),
        user=os.environ.get("DB_USER", "root"),
        password=os.environ.get("DB_PASSWORD", ""),
        autocommit=True,
    )
    cur = conn.cursor()
    try:
        if args.fresh:
            for d in ("temporal_engine", "rx_audit_db", "demo_inventory_db", "qa_temporal_db"):
                cur.execute(f"DROP DATABASE IF EXISTS `{d}`")
            print("[SETUP] Dropped existing showcase/engine databases.")

        ordered_scripts = [
            "01_engine_schema.sql",
            "02_engine_triggers_hash.sql",
            "03_engine_time_travel_attach.sql",
            "04_branch_sps.sql",
            "05_diff_merge_sps.sql",
            "06_seed.sql",
        ]
        for fname in ordered_scripts:
            path = ROOT_DIR / fname
            if not path.is_file():
                print(f"[SETUP] Skipping absent optional file: {fname}")
                continue
            db_mod.execute_sql_script(cur, path)
            print(f"[SETUP] Executed {fname}")

        if args.with_qa:
            qa_path = ROOT_DIR / "test_suite.sql"
            res_sets = db_mod.execute_sql_script(cur, qa_path)
            print(f"[QA] Executed test_suite.sql ({len(res_sets)} result sets)")
            for rset in res_sets:
                if rset and len(rset[0]) == 4 and rset[0][2] in ("PASS", "FAIL"):
                    for row in rset:
                        print(f"  [{row[2]}] {row[1]} ({row[3]})")
    finally:
        cur.close()
        conn.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

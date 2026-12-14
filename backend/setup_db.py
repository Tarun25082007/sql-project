#!/usr/bin/env python3
"""One-command MySQL 8.0+ setup & seed runner for temporal."""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

import mysql.connector

BACKEND_DIR = Path(__file__).resolve().parent
ROOT_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import db as db_mod  # noqa: E402


REQUIRED_SCRIPTS = (
    "01_schema.sql",
    "02_triggers.sql",
    "03_time_travel.sql",
)
OPTIONAL_SCRIPTS = (
    "04_branches.sql",
    "05_merge.sql",
    "06_seed.sql",
)


def verify_prerequisites(cur, root_dir: Path, with_qa: bool) -> None:
    """Verify MySQL >= 8.0 and required SQL scripts exist before dropping any databases."""
    cur.execute("SELECT VERSION()")
    row = cur.fetchone()
    version_str = str(row[0]) if row else ""
    match = re.match(r"^(\d+)", version_str)
    major = int(match.group(1)) if match else 0
    if major < 8:
        raise RuntimeError(f"MySQL 8.0+ is required; connected server reports '{version_str}'.")

    missing_required = [fname for fname in REQUIRED_SCRIPTS if not (root_dir / fname).is_file()]
    if missing_required:
        raise FileNotFoundError(
            "Missing required SQL engine script(s): "
            + ", ".join(missing_required)
            + ". Reconcile branches/worktrees before running setup_db.py."
        )

    if with_qa and not (root_dir / "test_suite.sql").is_file():
        raise FileNotFoundError("Missing test_suite.sql in repository root (required when --with-qa is set).")


def is_clean_showcase_ready(cur) -> bool:
    """Return True when temporal and showcase DBs exist, qa_temporal_db is absent, and tables_reg is populated."""
    cur.execute(
        """
        SELECT SCHEMA_NAME
          FROM INFORMATION_SCHEMA.SCHEMATA
         WHERE SCHEMA_NAME IN ('temporal', 'rx_audit_db', 'demo_inventory_db', 'qa_temporal_db')
        """
    )
    present = {row[0] for row in cur.fetchall()}
    required = {"temporal", "rx_audit_db", "demo_inventory_db"}
    if not required.issubset(present) or "qa_temporal_db" in present:
        return False
    try:
        cur.execute("SELECT COUNT(*) FROM temporal.tables_reg")
        row = cur.fetchone()
        return bool(row and int(row[0]) >= 1)
    except Exception:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize temporal, seed showcase DBs, and optionally run SQL QA.")
    parser.add_argument("--fresh", action="store_true", help="Drop and rebuild temporal, rx_audit_db, demo_inventory_db, qa_temporal_db.")
    parser.add_argument("--with-qa", action="store_true", help="Also execute test_suite.sql after seeding.")
    parser.add_argument(
        "--clean-start",
        action="store_true",
        help="Ensure temporal and seeded showcase DBs exist without qa_temporal_db (rebuilds cleanly if needed).",
    )
    args = parser.parse_args()

    db_mod.load_dotenv()
    conn = mysql.connector.connect(
        host=os.environ.get("DB_HOST", "localhost"),
        port=db_mod._parse_int_env("DB_PORT", 3306),
        user=os.environ.get("DB_USER", "root"),
        password=os.environ.get("DB_PASSWORD", ""),
        autocommit=True,
    )
    cur = conn.cursor()
    try:
        try:
            verify_prerequisites(cur, ROOT_DIR, args.with_qa)
        except (FileNotFoundError, RuntimeError) as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1

        do_fresh = args.fresh
        if args.clean_start and not args.fresh:
            if is_clean_showcase_ready(cur):
                print("[SETUP] Clean databases already initialized.")
                return 0
            do_fresh = True

        if do_fresh:
            for d in ("temporal", "rx_audit_db", "demo_inventory_db", "qa_temporal_db"):
                cur.execute(f"DROP DATABASE IF EXISTS `{d}`")
            print("[SETUP] Dropped existing showcase/engine databases.")

        for fname in REQUIRED_SCRIPTS:
            db_mod.execute_sql_script(cur, ROOT_DIR / fname)
            print(f"[SETUP] Executed {fname}")

        for fname in OPTIONAL_SCRIPTS:
            path = ROOT_DIR / fname
            if not path.is_file():
                print(f"[SETUP] Skipping absent optional file: {fname}")
                continue
            db_mod.execute_sql_script(cur, path)
            print(f"[SETUP] Executed {fname}")

        if args.with_qa:
            qa_path = ROOT_DIR / "test_suite.sql"
            qa_failed = False
            try:
                res_sets = db_mod.execute_sql_script(cur, qa_path)
            except Exception as exc:
                print(f"[ERROR] QA execution failed: {exc}", file=sys.stderr)
                return 1
            print(f"[QA] Executed test_suite.sql ({len(res_sets)} result sets)")
            for rset in res_sets:
                if rset and len(rset[0]) == 4 and rset[0][2] in ("PASS", "FAIL"):
                    for row in rset:
                        print(f"  [{row[2]}] {row[1]} ({row[3]})")
                        if row[2] != "PASS":
                            qa_failed = True
            if qa_failed:
                print("[ERROR] One or more SQL QA assertions returned FAIL.", file=sys.stderr)
                return 1
    finally:
        cur.close()
        conn.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

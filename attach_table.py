#!/usr/bin/env python3
"""Attach temporal audit triggers to any MySQL 8.0+ table."""

import os
import sys
import warnings
from pathlib import Path
import mysql.connector

ROOT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from db import load_dotenv  # noqa: E402


def main() -> int:
    if len(sys.argv) != 3:
        print("Usage: python attach_table.py <db_name> <table_name>", file=sys.stderr)
        return 1

    db_name = sys.argv[1].strip()
    table_name = sys.argv[2].strip()
    if not db_name or not table_name:
        print("Error: <db_name> and <table_name> must be non-empty.", file=sys.stderr)
        return 1

    load_dotenv(ROOT_DIR / ".env")

    try:
        conn = mysql.connector.connect(
            host=os.environ.get("DB_HOST", "localhost"),
            port=int(os.environ.get("DB_PORT", "3306")),
            user=os.environ.get("DB_USER", "root"),
            password=os.environ.get("DB_PASSWORD", ""),
            database="temporal",
        )
    except mysql.connector.Error as err:
        print(f"Database connection failed: {err}", file=sys.stderr)
        return 1

    cursor = conn.cursor()
    try:
        cursor.callproc("sp_attach", (db_name, table_name))

        statements = []
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            for result in cursor.stored_results():
                for row in result.fetchall():
                    statements.append((row[0], row[1]))

        if not statements:
            print(f"No DDL statements returned for {db_name}.{table_name}.", file=sys.stderr)
            return 1

        for _step_order, sql_statement in sorted(statements, key=lambda x: x[0]):
            cursor.execute(sql_statement)

        conn.commit()
        print(
            f"Successfully attached temporal audit triggers to {db_name}.{table_name} "
            f"({len(statements)} DDL statements executed)."
        )
        return 0
    except mysql.connector.Error as err:
        conn.rollback()
        print(f"Failed to attach triggers to {db_name}.{table_name}: {err}", file=sys.stderr)
        return 1
    finally:
        cursor.close()
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())

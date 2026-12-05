#!/usr/bin/env python3
"""Attach temporal_engine audit triggers to any MySQL 8.0+ table."""

import os
import sys
import warnings
from pathlib import Path
import mysql.connector


def load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from .env into os.environ if not already set."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def main() -> int:
    if len(sys.argv) != 3:
        print("Usage: python attach_table.py <db_name> <table_name>", file=sys.stderr)
        return 1

    db_name = sys.argv[1]
    table_name = sys.argv[2]

    load_dotenv(Path(__file__).resolve().parent / ".env")

    try:
        conn = mysql.connector.connect(
            host=os.environ.get("DB_HOST", "localhost"),
            port=int(os.environ.get("DB_PORT", "3306")),
            user=os.environ.get("DB_USER", "root"),
            password=os.environ.get("DB_PASSWORD", ""),
            database="temporal_engine",
        )
    except mysql.connector.Error as err:
        print(f"Database connection failed: {err}", file=sys.stderr)
        return 1

    cursor = conn.cursor()
    try:
        cursor.callproc("sp_generate_attach_sql", (db_name, table_name))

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
            f"Successfully attached temporal_engine audit triggers to {db_name}.{table_name} "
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

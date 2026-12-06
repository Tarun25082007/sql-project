"""Thin, ORM-free MySQL 8.0+ database helpers for temporal_engine."""

from __future__ import annotations

import json
import os
import warnings
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import mysql.connector
from mysql.connector import pooling


ROOT_DIR = Path(__file__).resolve().parent.parent
_POOL: pooling.MySQLConnectionPool | None = None


def load_dotenv(env_path: Path | None = None) -> None:
    """Load key=value pairs from .env into os.environ if not already set."""
    target = env_path or (ROOT_DIR / ".env")
    if not target.is_file():
        return
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def get_pool() -> pooling.MySQLConnectionPool:
    """Return a lazy singleton MySQL connection pool."""
    global _POOL
    if _POOL is None:
        load_dotenv()
        _POOL = pooling.MySQLConnectionPool(
            pool_name="temporal_engine_pool",
            pool_size=6,
            host=os.environ.get("DB_HOST", "localhost"),
            port=int(os.environ.get("DB_PORT", "3306")),
            user=os.environ.get("DB_USER", "root"),
            password=os.environ.get("DB_PASSWORD", ""),
            database="temporal_engine",
            autocommit=False,
        )
    return _POOL


def get_connection():
    """Acquire a pooled MySQL connection."""
    return get_pool().get_connection()


def execute_sql_script(cursor, sql_path: Path) -> list[list[tuple]]:
    """Execute a MySQL script supporting DELIMITER directives and return result sets."""
    delimiter = ";"
    buffer: list[str] = []
    results: list[list[tuple]] = []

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
                if cursor.with_rows:
                    results.append(cursor.fetchall())
                while cursor.nextset():
                    if cursor.with_rows:
                        results.append(cursor.fetchall())

    leftover = "\n".join(buffer).strip()
    if leftover:
        cursor.execute(leftover)
        if cursor.with_rows:
            results.append(cursor.fetchall())
        while cursor.nextset():
            if cursor.with_rows:
                results.append(cursor.fetchall())
    return results


def quote_ident(identifier: str) -> str:
    """Quote a validated SQL identifier safely with backticks."""
    return "`" + identifier.replace("`", "``") + "`"


def serialize_value(val: Any) -> Any:
    """Convert MySQL driver types to JSON-serializable values."""
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S.%f")
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8", errors="replace")
    return val


def serialize_row(columns: list[str], row: tuple[Any, ...]) -> dict[str, Any]:
    """Convert a cursor row tuple into a JSON-friendly dict."""
    record: dict[str, Any] = {}
    for col, val in zip(columns, row):
        if col in ("row_data", "base_snapshot", "source_snapshot", "target_snapshot") and isinstance(val, str):
            try:
                record[col] = json.loads(val)
                continue
            except json.JSONDecodeError:
                pass
        record[col] = serialize_value(val)
    return record


def call_proc_dicts(cursor, proc_name: str, args: tuple[Any, ...]) -> list[list[dict[str, Any]]]:
    """Execute a stored procedure and return each result set as a list of dicts."""
    cursor.callproc(proc_name, args)
    sets: list[list[dict[str, Any]]] = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        for result in cursor.stored_results():
            cols = list(result.column_names)
            rows = [serialize_row(cols, r) for r in result.fetchall()]
            sets.append(rows)
    return sets


def get_installed_procedures(cursor) -> dict[str, list[str]]:
    """Inspect INFORMATION_SCHEMA for installed temporal_engine routines and parameters."""
    cursor.execute(
        """
        SELECT r.ROUTINE_NAME, p.PARAMETER_NAME
          FROM INFORMATION_SCHEMA.ROUTINES r
          LEFT JOIN INFORMATION_SCHEMA.PARAMETERS p
            ON p.SPECIFIC_SCHEMA = r.ROUTINE_SCHEMA
           AND p.SPECIFIC_NAME   = r.ROUTINE_NAME
           AND p.PARAMETER_MODE  = 'IN'
         WHERE r.ROUTINE_SCHEMA = 'temporal_engine'
           AND r.ROUTINE_TYPE   = 'PROCEDURE'
         ORDER BY r.ROUTINE_NAME ASC, p.ORDINAL_POSITION ASC
        """
    )
    procs: dict[str, list[str]] = {}
    for proc_name, param_name in cursor.fetchall():
        bucket = procs.setdefault(proc_name, [])
        if param_name is not None:
            bucket.append(param_name)
    return procs


def validate_registered_table(cursor, db_name: str, table_name: str) -> str:
    """Verify (db_name, table_name) is registered in temporal_engine and return pk_column."""
    cursor.execute(
        """
        SELECT pk_column
          FROM temporal_engine.registered_tables
         WHERE db_name = %s
           AND table_name = %s
        """,
        (db_name, table_name),
    )
    row = cursor.fetchone()
    if not row:
        raise LookupError(f"Table '{db_name}.{table_name}' is not registered in temporal_engine")
    return str(row[0])


def get_table_columns(cursor, db_name: str, table_name: str) -> list[dict[str, Any]]:
    """Fetch column metadata for a table from INFORMATION_SCHEMA."""
    cursor.execute(
        """
        SELECT
          c.COLUMN_NAME,
          c.DATA_TYPE,
          c.COLUMN_TYPE,
          c.IS_NULLABLE,
          c.COLUMN_KEY,
          c.EXTRA,
          c.COLUMN_DEFAULT
        FROM INFORMATION_SCHEMA.COLUMNS c
        WHERE c.TABLE_SCHEMA = %s
          AND c.TABLE_NAME = %s
        ORDER BY c.ORDINAL_POSITION ASC
        """,
        (db_name, table_name),
    )
    cols = []
    for name, data_type, col_type, nullable, col_key, extra, default_val in cursor.fetchall():
        cols.append(
            {
                "name": name,
                "data_type": data_type,
                "column_type": col_type,
                "nullable": nullable == "YES",
                "is_primary_key": col_key == "PRI",
                "auto_increment": "auto_increment" in (extra or "").lower(),
                "default": serialize_value(default_val),
            }
        )
    return cols

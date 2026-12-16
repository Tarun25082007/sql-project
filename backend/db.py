"""Thin, ORM-free MySQL 8.0+ database helpers for temporal."""

from __future__ import annotations

import json
import os
import threading
import warnings
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

import mysql.connector
from mysql.connector import pooling


ROOT_DIR = Path(__file__).resolve().parent.parent
_POOL: pooling.MySQLConnectionPool | None = None
_POOL_LOCK = threading.Lock()
_JSON_COLS = frozenset({"row_data", "base_snapshot", "source_snapshot", "target_snapshot", "manual_snapshot"})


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


def _parse_int_env(name: str, default: int) -> int:
    """Parse an integer environment variable, falling back to default if unset or blank."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def get_pool() -> pooling.MySQLConnectionPool:
    """Return a thread-safe lazy singleton MySQL connection pool."""
    global _POOL
    if _POOL is not None:
        return _POOL
    with _POOL_LOCK:
        if _POOL is None:
            load_dotenv()
            raw_size = _parse_int_env("DB_POOL_SIZE", 16)
            pool_size = min(max(raw_size, 2), 32)
            pool_kwargs: dict[str, Any] = {
                "pool_name": "temporal_pool",
                "pool_size": pool_size,
                "host": os.environ.get("DB_HOST", "localhost"),
                "port": _parse_int_env("DB_PORT", 3306),
                "user": os.environ.get("DB_USER", "root"),
                "password": os.environ.get("DB_PASSWORD", ""),
                "database": "temporal",
                "autocommit": False,
            }
            ssl_ca = os.environ.get("DB_SSL_CA", "").strip()
            if ssl_ca:
                pool_kwargs["ssl_ca"] = ssl_ca
                pool_kwargs["ssl_verify_cert"] = (
                    os.environ.get("DB_SSL_VERIFY", "1").strip().lower() not in ("0", "false", "no")
                )
            _POOL = pooling.MySQLConnectionPool(**pool_kwargs)
    return _POOL


def reset_pool() -> None:
    """Clear the cached connection pool so subsequent calls reinitialize it."""
    global _POOL
    with _POOL_LOCK:
        _POOL = None


def get_connection():
    """Acquire a pooled MySQL connection."""
    return get_pool().get_connection()


@contextmanager
def connection_scope() -> Iterator[tuple[Any, Any]]:
    """Acquire a pooled (conn, cur) pair and guarantee session-var cleanup on exit."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        yield conn, cur
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            cur.execute("SET @actor = NULL, @branch = NULL")
        except Exception:
            pass
        try:
            if getattr(conn, "in_transaction", False):
                conn.rollback()
        except Exception:
            pass
        try:
            cur.close()
        finally:
            conn.close()


def _strip_sql_comments(
    line: str,
    in_single: bool,
    in_double: bool,
    in_backtick: bool,
    in_block_comment: bool,
) -> tuple[str, bool, bool, bool, bool]:
    """Strip `--` and `/* ... */` comments outside quoted SQL literals/identifiers."""
    i = 0
    n = len(line)
    out: list[str] = []
    while i < n:
        ch = line[i]
        if in_block_comment:
            if ch == "*" and i + 1 < n and line[i + 1] == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_single:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(line[i + 1])
                i += 2
                continue
            if ch == "'":
                if i + 1 < n and line[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                in_single = False
        elif in_double:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(line[i + 1])
                i += 2
                continue
            if ch == '"':
                if i + 1 < n and line[i + 1] == '"':
                    out.append('"')
                    i += 2
                    continue
                in_double = False
        elif in_backtick:
            out.append(ch)
            if ch == "`":
                if i + 1 < n and line[i + 1] == "`":
                    out.append("`")
                    i += 2
                    continue
                in_backtick = False
        else:
            if ch == "'":
                in_single = True
                out.append(ch)
            elif ch == '"':
                in_double = True
                out.append(ch)
            elif ch == "`":
                in_backtick = True
                out.append(ch)
            elif ch == "/" and i + 1 < n and line[i + 1] == "*":
                in_block_comment = True
                out.append(" ")
                i += 2
                continue
            elif ch == "-" and i + 1 < n and line[i + 1] == "-" and (i + 2 == n or line[i + 2].isspace()):
                return "".join(out).rstrip(), in_single, in_double, in_backtick, in_block_comment
            else:
                out.append(ch)
        i += 1
    return "".join(out), in_single, in_double, in_backtick, in_block_comment


def _exec_statement(cursor, stmt: str, sql_path: Path, start_line: int, results: list[list[tuple]]) -> None:
    """Execute one SQL statement and collect result sets with file/line error context."""
    try:
        cursor.execute(stmt)
        if cursor.with_rows:
            results.append(cursor.fetchall())
        while cursor.nextset():
            if cursor.with_rows:
                results.append(cursor.fetchall())
    except Exception as exc:
        raise RuntimeError(f"SQL execution failed in {sql_path.name} near line {start_line}: {exc}") from exc


def execute_sql_script(cursor, sql_path: Path) -> list[list[tuple]]:
    """Execute a MySQL script supporting DELIMITER directives and return result sets."""
    delimiter = ";"
    buffer: list[str] = []
    results: list[list[tuple]] = []
    stmt_start_line = 1
    in_single = False
    in_double = False
    in_backtick = False
    in_block_comment = False

    for line_no, raw_line in enumerate(sql_path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw_line.strip()
        if not (in_single or in_double or in_backtick or in_block_comment):
            if not stripped or stripped.startswith("--"):
                continue
            if stripped.upper().startswith("DELIMITER "):
                delimiter = stripped.split(None, 1)[1].strip()
                continue

        cleaned_line, in_single, in_double, in_backtick, in_block_comment = _strip_sql_comments(
            raw_line, in_single, in_double, in_backtick, in_block_comment
        )
        if not cleaned_line.strip() and not buffer:
            continue

        if not buffer:
            stmt_start_line = line_no
        buffer.append(cleaned_line)
        joined = "\n".join(buffer)
        if not (in_single or in_double or in_backtick or in_block_comment) and joined.rstrip().endswith(delimiter):
            stmt = joined.rstrip()[: -len(delimiter)].strip()
            buffer.clear()
            if stmt:
                _exec_statement(cursor, stmt, sql_path, stmt_start_line, results)

    leftover = "\n".join(buffer).strip()
    if leftover:
        _exec_statement(cursor, leftover, sql_path, stmt_start_line, results)
    return results


def quote_ident(identifier: str) -> str:
    """Quote a validated SQL identifier safely with backticks."""
    return "`" + identifier.replace("`", "``") + "`"


def serialize_value(val: Any) -> Any:
    """Convert MySQL driver types to JSON-serializable values without Decimal precision loss."""
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S.%f")
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, Decimal):
        return str(val)
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8", errors="replace")
    return val


def serialize_row(
    columns: list[str],
    row: tuple[Any, ...],
    json_columns: frozenset[str] | set[str] | None = None,
) -> dict[str, Any]:
    """Convert a cursor row tuple into a JSON-friendly dict."""
    record: dict[str, Any] = {}
    is_json_col = json_columns or frozenset()
    for col, val in zip(columns, row):
        if isinstance(val, (bytes, bytearray)):
            val = val.decode("utf-8", errors="replace")
        if isinstance(val, str) and (col in _JSON_COLS or col in is_json_col):
            trimmed = val.strip()
            if trimmed:
                try:
                    record[col] = json.loads(trimmed)
                    continue
                except json.JSONDecodeError:
                    pass
        record[col] = serialize_value(val)
    return record


def call_proc_dicts(
    cursor,
    proc_name: str,
    args: tuple[Any, ...],
    json_columns: frozenset[str] | set[str] | None = None,
) -> list[list[dict[str, Any]]]:
    """Execute a stored procedure and return each result set as a list of dicts."""
    cursor.callproc(proc_name, args)
    sets: list[list[dict[str, Any]]] = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        for result in cursor.stored_results():
            cols = list(result.column_names)
            rows = [serialize_row(cols, r, json_columns=json_columns) for r in result.fetchall()]
            sets.append(rows)
    return sets


def get_installed_procedure_specs(cursor) -> dict[str, list[dict[str, str]]]:
    """Inspect INFORMATION_SCHEMA for installed temporal routines and full parameter specs."""
    cursor.execute(
        """
        SELECT r.ROUTINE_NAME, p.PARAMETER_NAME, p.PARAMETER_MODE, p.DATA_TYPE
          FROM INFORMATION_SCHEMA.ROUTINES r
          LEFT JOIN INFORMATION_SCHEMA.PARAMETERS p
            ON p.SPECIFIC_SCHEMA = r.ROUTINE_SCHEMA
           AND p.SPECIFIC_NAME   = r.ROUTINE_NAME
         WHERE r.ROUTINE_SCHEMA = 'temporal'
           AND r.ROUTINE_TYPE   = 'PROCEDURE'
         ORDER BY r.ROUTINE_NAME ASC, p.ORDINAL_POSITION ASC
        """
    )
    procs: dict[str, list[dict[str, str]]] = {}
    for proc_name, param_name, param_mode, data_type in cursor.fetchall():
        bucket = procs.setdefault(proc_name, [])
        if param_name is not None:
            bucket.append(
                {
                    "name": str(param_name),
                    "mode": str(param_mode or "IN").upper(),
                    "data_type": str(data_type or "").lower(),
                }
            )
    return procs


def get_installed_procedures(cursor) -> dict[str, list[str]]:
    """Backward-compatible helper returning IN parameter names per temporal procedure."""
    specs = get_installed_procedure_specs(cursor)
    return {
        proc_name: [p["name"] for p in params if p["mode"] == "IN"]
        for proc_name, params in specs.items()
    }


def validate_registered_table(cursor, db_name: str, table_name: str) -> str:
    """Verify (db_name, table_name) is registered in temporal and return pk_column."""
    cursor.execute(
        """
        SELECT pk_column
          FROM temporal.tables_reg
         WHERE db_name = %s
           AND table_name = %s
        """,
        (db_name, table_name),
    )
    row = cursor.fetchone()
    if not row:
        raise LookupError(f"Table '{db_name}.{table_name}' is not registered in temporal")
    return str(row[0])


def _parse_enum_values(col_type: str) -> list[str]:
    """Parse MySQL ENUM('a','b''c') definition into a list of string values."""
    text = (col_type or "").strip()
    if not text.lower().startswith("enum(") or not text.endswith(")"):
        return []
    inner = text[5:-1]
    values: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        while i < n and inner[i] in (" ", ",", "\t"):
            i += 1
        if i >= n or inner[i] != "'":
            break
        i += 1
        buf: list[str] = []
        while i < n:
            ch = inner[i]
            if ch == "\\" and i + 1 < n:
                buf.append(inner[i + 1])
                i += 2
            elif ch == "'":
                if i + 1 < n and inner[i + 1] == "'":
                    buf.append("'")
                    i += 2
                else:
                    i += 1
                    break
            else:
                buf.append(ch)
                i += 1
        values.append("".join(buf))
    return values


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
        extra_lower = (extra or "").lower()
        dtype_lower = (data_type or "").lower()
        cols.append(
            {
                "name": name,
                "data_type": data_type,
                "column_type": col_type,
                "nullable": nullable == "YES",
                "is_primary_key": col_key == "PRI",
                "auto_increment": "auto_increment" in extra_lower,
                "default_generated": "default_generated" in extra_lower,
                "enum_values": _parse_enum_values(col_type) if dtype_lower == "enum" else [],
                "default": serialize_value(default_val),
            }
        )
    return cols

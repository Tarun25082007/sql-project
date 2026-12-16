#!/usr/bin/env python3
"""Thin, ORM-free HTTP/JSON API server and static UI host for temporal."""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import re
import sys
import traceback
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from mysql.connector import errors as mysql_errors

# Ensure sibling imports work whether invoked via `python backend/app.py` or `-m`
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import db as db_mod  # noqa: E402


FRONTEND_DIR = BACKEND_DIR.parent / "frontend"
SYSTEM_SCHEMAS = ("temporal", "mysql", "information_schema", "performance_schema", "sys")
MAX_REQUEST_BODY_BYTES = 1_048_576
ROW_PREVIEW_LIMIT = 250
TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?$")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
VARCHAR_RE = re.compile(r"^VARCHAR\((\d{1,5})\)$")
DECIMAL_RE = re.compile(r"^DECIMAL\((\d{1,2}),\s*(\d{1,2})\)$")
SIMPLE_COL_TYPES = frozenset({"INT", "BIGINT", "SMALLINT", "BOOLEAN", "TEXT", "DATE", "DATETIME", "DATETIME(6)", "TIMESTAMP", "DOUBLE", "FLOAT", "JSON"})
PK_TYPE_SQL = {
    "INT AUTO_INCREMENT": "INT NOT NULL AUTO_INCREMENT",
    "BIGINT AUTO_INCREMENT": "BIGINT NOT NULL AUTO_INCREMENT",
    "INT": "INT NOT NULL",
    "VARCHAR(64)": "VARCHAR(64) NOT NULL",
}
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _validate_ident(raw: Any, label: str) -> str:
    val = str(raw or "").strip()
    if not IDENT_RE.match(val):
        raise ValueError(f"Invalid {label}: use 1-64 letters, digits, or underscores starting with a letter or '_'")
    return val


def _validate_col_type(raw: Any) -> str:
    val = re.sub(r"\s+", " ", str(raw or "").strip().upper())
    if val in SIMPLE_COL_TYPES:
        return val
    m = VARCHAR_RE.match(val)
    if m:
        n = int(m.group(1))
        if 1 <= n <= 16000:
            return f"VARCHAR({n})"
        raise ValueError("VARCHAR length must be between 1 and 16000")
    m = DECIMAL_RE.match(val)
    if m:
        p, s = int(m.group(1)), int(m.group(2))
        if 1 <= p <= 65 and 0 <= s <= 30 and s <= p:
            return f"DECIMAL({p},{s})"
        raise ValueError("Invalid DECIMAL(precision,scale)")
    raise ValueError(f"Unsupported column type '{raw}'")


class PayloadTooLargeError(Exception):
    """Raised when an HTTP request body exceeds MAX_REQUEST_BODY_BYTES."""


class UnsupportedMediaTypeError(Exception):
    """Raised when a mutating HTTP request lacks application/json Content-Type."""


def _is_debug() -> bool:
    return os.environ.get("API_DEBUG", "").strip().lower() in ("1", "true", "yes")


def _clean_ts(raw_ts: str | None) -> str | None:
    if not raw_ts:
        return None
    val = raw_ts.strip().replace("T", " ")
    return val or None


def _dumps_json_exact(value: Any) -> str:
    """Serialize JSON payloads preserving Decimal values as exact JSON numbers."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Non-finite Decimal value is not valid JSON")
        return str(value)
    if isinstance(value, dict):
        items = ", ".join(f"{json.dumps(str(k))}: {_dumps_json_exact(v)}" for k, v in value.items())
        return "{" + items + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_dumps_json_exact(v) for v in value) + "]"
    if isinstance(value, (datetime, date)):
        return json.dumps(db_mod.serialize_value(value))
    return json.dumps(value, default=str)


def _pick_proc(
    procs: dict[str, list[dict[str, str]]],
    candidates: tuple[str, ...],
) -> tuple[str | None, list[dict[str, str]]]:
    for name in candidates:
        if name in procs:
            return name, procs[name]
    return None, []


def _bind_proc_args(
    proc_name: str,
    param_specs: list[dict[str, str]],
    args_map: dict[str, Any],
    fallback: tuple[Any, ...],
) -> tuple[Any, ...]:
    """Bind stored-procedure arguments strictly by parameter spec (IN/INOUT/OUT)."""
    if not param_specs:
        return fallback
    bound: list[Any] = []
    for spec in param_specs:
        mode = spec.get("mode", "IN").upper()
        pname = spec["name"]
        if mode == "OUT":
            bound.append(None)
        else:
            if pname not in args_map:
                raise RuntimeError(
                    f"Stored procedure '{proc_name}' requires unmapped {mode} parameter '{pname}'"
                )
            bound.append(args_map[pname])
    return tuple(bound)


def _default_port(scheme: str) -> int:
    return 443 if scheme == "https" else 80


def _branch_pk_lock_name(db_name: str, table_name: str) -> str:
    """Return a deterministic <=64-char MySQL GET_LOCK name for branch PK allocation."""
    digest = hashlib.sha256(f"{db_name}\0{table_name}".encode("utf-8")).hexdigest()[:48]
    return f"te_pk:{digest}"


class TemporalHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server with daemon worker threads for clean Ctrl+C shutdown."""

    daemon_threads = True


class TemporalHandler(BaseHTTPRequestHandler):
    """REST JSON API + static asset handler."""

    server_version = "TemporalEngineAPI/1.0"

    def setup(self) -> None:
        super().setup()
        if self.request is not None:
            self.request.settimeout(30.0)

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"[API] {self.address_string()} - {format % args}\n")

    def _send_security_headers(self, is_html: bool = False) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if is_html:
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
                "base-uri 'self'; frame-ancestors 'none'; form-action 'self'",
            )

    def _send_json(self, status: int, payload: Any, head_only: bool = False) -> None:
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if status == HTTPStatus.REQUEST_ENTITY_TOO_LARGE:
            self.send_header("Connection", "close")
            self.close_connection = True
        self._send_security_headers(is_html=False)
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _handle_exception(self, exc: Exception) -> None:
        if isinstance(exc, UnsupportedMediaTypeError):
            self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": str(exc)})
        elif isinstance(exc, PayloadTooLargeError):
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
        elif isinstance(exc, PermissionError):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
        elif isinstance(exc, LookupError):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        elif isinstance(exc, ValueError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        elif isinstance(exc, mysql_errors.PoolError):
            traceback.print_exc(file=sys.stderr)
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": "Database connection pool exhausted. Please retry shortly."},
            )
        elif isinstance(exc, mysql_errors.DatabaseError):
            sqlstate = str(exc.sqlstate or "")
            if sqlstate == "45000":
                self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": exc.msg or str(exc), "sqlstate": sqlstate})
            elif _is_debug() or sqlstate.startswith(("22", "23")):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": exc.msg or str(exc), "sqlstate": sqlstate})
            else:
                sys.stderr.write(f"[API] DatabaseError ({sqlstate}): {exc.msg or exc}\n")
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Database operation failed", "sqlstate": sqlstate})
        else:
            traceback.print_exc(file=sys.stderr)
            msg = str(exc) if _is_debug() else "Internal server error"
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": msg})

    def _allowed_hostnames(self) -> set[str] | None:
        raw_extra = os.environ.get("API_ALLOWED_HOSTS", "").strip()
        extra = {h.strip().lower() for h in raw_extra.split(",") if h.strip()} if raw_extra else set()
        server_addr = getattr(self.server, "server_address", ("127.0.0.1", 0))
        bind_host = str(server_addr[0] or "127.0.0.1").lower()
        if bind_host in LOOPBACK_HOSTS:
            return set(LOOPBACK_HOSTS) | extra
        if extra:
            return set(LOOPBACK_HOSTS) | {bind_host} | extra
        return None

    def _validate_host_header(self) -> tuple[str, str, int | None]:
        req_host = (self.headers.get("Host") or "").strip().lower()
        if not req_host:
            return "", "", None
        if any(ch.isspace() for ch in req_host) or any(ch in req_host for ch in ("@", "/", "?")):
            raise PermissionError("Invalid Host header")
        parsed_req = urlparse(f"http://{req_host}")
        req_hostname = (parsed_req.hostname or "").lower()
        if not req_hostname:
            raise PermissionError("Invalid Host header")
        allowed = self._allowed_hostnames()
        if allowed is not None and req_hostname not in allowed:
            raise PermissionError("Disallowed Host header")
        return req_host, req_hostname, parsed_req.port

    def _validate_api_auth(self, path: str) -> None:
        if not path.startswith("/api/"):
            return
        token = os.environ.get("API_TOKEN", "").strip()
        if not token:
            return
        auth = (self.headers.get("Authorization") or "").strip()
        if not auth.startswith("Bearer ") or not hmac.compare_digest(auth[7:].strip(), token):
            raise PermissionError("Invalid or missing API bearer token")

    def _validate_mutation_request(self, path: str) -> None:
        """Enforce Host allowlist, same-origin Origin header, auth token, and JSON Content-Type."""
        req_host, req_hostname, req_port = self._validate_host_header()
        self._validate_api_auth(path)

        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            parsed_origin = urlparse(origin)
            origin_scheme = parsed_origin.scheme.lower()
            origin_netloc = parsed_origin.netloc.lower()
            origin_host = (parsed_origin.hostname or "").lower()
            origin_port = parsed_origin.port
            if origin_scheme not in ("http", "https") or not origin_netloc:
                raise PermissionError("Invalid Origin header")
            if not req_host:
                raise PermissionError("Host header required when Origin is present")

            eff_origin_port = origin_port if origin_port is not None else _default_port(origin_scheme)
            eff_req_port = req_port if req_port is not None else _default_port("http")
            same_netloc = origin_netloc == req_host or (
                origin_host == req_hostname and eff_origin_port == eff_req_port
            )
            same_loopback = (
                origin_host in LOOPBACK_HOSTS
                and req_hostname in LOOPBACK_HOSTS
                and eff_origin_port == eff_req_port
            )
            if not (same_netloc or same_loopback):
                raise PermissionError("Cross-origin mutation request rejected")

        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            raise UnsupportedMediaTypeError("Content-Type must be application/json")

    def _read_json_body(self) -> dict[str, Any]:
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            raise ValueError("Chunked transfer encoding is not supported")
        raw_len = (self.headers.get("Content-Length") or "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header") from exc
        if length < 0:
            raise ValueError("Invalid Content-Length header")
        if length > MAX_REQUEST_BODY_BYTES:
            if length <= MAX_REQUEST_BODY_BYTES * 2:
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 65536))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            raise PayloadTooLargeError(f"Request body exceeds {MAX_REQUEST_BODY_BYTES} bytes limit")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        if len(raw) > MAX_REQUEST_BODY_BYTES:
            raise PayloadTooLargeError(f"Request body exceeds {MAX_REQUEST_BODY_BYTES} bytes limit")
        try:
            decoded = raw.decode("utf-8")
            data = json.loads(decoded)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid JSON request body: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    def _serve_static(self, rel_path: str, head_only: bool = False) -> None:
        if rel_path == "/favicon.ico" and not (FRONTEND_DIR / "favicon.ico").is_file():
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-cache")
            self._send_security_headers(is_html=False)
            self.end_headers()
            return

        base_dir = FRONTEND_DIR.resolve()
        clean = unquote(rel_path).lstrip("/") or "index.html"
        target = (base_dir / clean).resolve()
        if not target.is_relative_to(base_dir) or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Static asset not found"}, head_only=head_only)
            return

        mime, _ = mimetypes.guess_type(str(target))
        mime_type = mime or "application/octet-stream"
        is_text_like = mime_type.startswith("text/") or mime_type in (
            "application/javascript",
            "text/javascript",
            "application/json",
            "application/xml",
            "image/svg+xml",
        )
        content_type = f"{mime_type}; charset=utf-8" if is_text_like else mime_type
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self._send_security_headers(is_html=(mime_type == "text/html"))
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def do_HEAD(self) -> None:
        try:
            self._validate_host_header()
            path = urlparse(self.path).path
            self._validate_api_auth(path)
            if not path.startswith("/api/"):
                self._serve_static(path, head_only=True)
                return
            if path == "/api/health":
                self._handle_health(head_only=True)
            else:
                self._send_json(
                    HTTPStatus.METHOD_NOT_ALLOWED,
                    {"error": f"HEAD not supported on {path}"},
                    head_only=True,
                )
        except Exception as exc:
            self._handle_exception(exc)

    def do_GET(self) -> None:
        try:
            self._validate_host_header()
            parsed = urlparse(self.path)
            path = parsed.path
            self._validate_api_auth(path)
            qs = {k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}

            if not path.startswith("/api/"):
                self._serve_static(path)
                return

            if path == "/api/health":
                self._handle_health()
            elif path == "/api/databases":
                self._handle_databases()
            elif path == "/api/schema":
                self._handle_schema(qs)
            elif path == "/api/rows":
                self._handle_get_rows(qs)
            elif path == "/api/time-travel":
                self._handle_time_travel(qs)
            elif path == "/api/timeline":
                self._handle_timeline(qs)
            elif path == "/api/verify-chain":
                self._handle_verify_chain(qs)
            elif path == "/api/ledger":
                self._handle_ledger(qs)
            elif path == "/api/branches":
                self._handle_get_branches(qs)
            elif path == "/api/diff":
                self._handle_diff(qs)
            elif path == "/api/conflicts":
                self._handle_get_conflicts(qs)
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})
        except Exception as exc:
            self._handle_exception(exc)

    def do_POST(self) -> None:
        self._dispatch_mutation("POST")

    def do_PUT(self) -> None:
        self._dispatch_mutation("PUT")

    def do_DELETE(self) -> None:
        self._dispatch_mutation("DELETE")

    def _dispatch_mutation(self, method: str) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            self._validate_mutation_request(path)
            body = self._read_json_body()
            if path == "/api/databases" and method == "POST":
                self._handle_create_database(body)
            elif path == "/api/tables" and method == "POST":
                self._handle_create_table(body)
            elif path == "/api/attach" and method == "POST":
                self._handle_attach(body)
            elif path == "/api/rows" and method == "POST":
                self._handle_insert_row(body)
            elif path == "/api/rows" and method == "PUT":
                self._handle_update_row(body)
            elif path == "/api/rows" and method == "DELETE":
                self._handle_delete_row(body)
            elif path == "/api/branches" and method == "POST":
                self._handle_create_branch(body)
            elif path == "/api/branches/close" and method == "POST":
                self._handle_close_branch(body)
            elif path == "/api/merge" and method == "POST":
                self._handle_merge_branch(body)
            elif path == "/api/conflicts/resolve" and method == "POST":
                self._handle_resolve_conflict(body)
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {method} {path}"})
        except Exception as exc:
            self._handle_exception(exc)

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------
    def _handle_health(self, head_only: bool = False) -> None:
        with db_mod.connection_scope() as (_conn, cur):
            cur.execute("SELECT VERSION(), CURRENT_TIMESTAMP(6)")
            ver, now_ts = cur.fetchone()
            procs = db_mod.get_installed_procedure_specs(cur)
            branch_proc, _ = _pick_proc(procs, ("sp_branch",))
            branch_close_proc, _ = _pick_proc(procs, ("sp_branch_close",))
            branch_list_proc, _ = _pick_proc(procs, ("sp_branches",))
            branch_write_proc, _ = _pick_proc(procs, ("sp_branch_write",))
            diff_proc, _ = _pick_proc(procs, ("sp_diff",))
            merge_proc, _ = _pick_proc(procs, ("sp_merge",))
            conflicts_list_proc, _ = _pick_proc(procs, ("sp_conflicts",))
            resolve_proc, _ = _pick_proc(procs, ("sp_resolve",))

            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "mysql_version": ver,
                    "server_time": db_mod.serialize_value(now_ts),
                    "installed_procedures": sorted(procs.keys()),
                    "capabilities": {
                        "core_temporal": all(
                            p in procs
                            for p in (
                                "sp_init_db",
                                "sp_attach",
                                "sp_as_of",
                                "sp_history",
                                "sp_verify",
                            )
                        ),
                        "branch_create": branch_proc,
                        "branch_close": branch_close_proc,
                        "branch_list": branch_list_proc,
                        "branch_record_change": branch_write_proc,
                        "branch_diff": diff_proc,
                        "branch_merge": merge_proc,
                        "conflicts_list": conflicts_list_proc,
                        "conflict_resolve": resolve_proc,
                    },
                },
                head_only=head_only,
            )

    def _handle_databases(self) -> None:
        with db_mod.connection_scope() as (_conn, cur):
            cur.execute(
                """
                SELECT db_name, table_name, pk_column, registered_at
                  FROM temporal.tables_reg
                 ORDER BY db_name ASC, table_name ASC
                """
            )
            registered: list[dict[str, Any]] = []
            reg_set: set[tuple[str, str]] = set()
            for db_name, tbl, pk_col, reg_at in cur.fetchall():
                reg_set.add((db_name, tbl))
                registered.append(
                    {
                        "db_name": db_name,
                        "table_name": tbl,
                        "pk_column": pk_col,
                        "registered_at": db_mod.serialize_value(reg_at),
                    }
                )

            placeholders = ", ".join(["%s"] * len(SYSTEM_SCHEMAS))
            cur.execute(
                f"""
                SELECT SCHEMA_NAME
                  FROM INFORMATION_SCHEMA.SCHEMATA
                 WHERE LOWER(SCHEMA_NAME) NOT IN ({placeholders})
                 ORDER BY SCHEMA_NAME ASC
                """,
                SYSTEM_SCHEMAS,
            )
            schemas = [row[0] for row in cur.fetchall()]

            cur.execute("SELECT @@lower_case_table_names")
            lctn_row = cur.fetchone()
            case_insensitive = bool(lctn_row and int(lctn_row[0]) != 0)
            reg_keys = {(d.lower(), t.lower()) for d, t in reg_set} if case_insensitive else reg_set

            cur.execute(
                f"""
                SELECT t.TABLE_SCHEMA, t.TABLE_NAME
                  FROM INFORMATION_SCHEMA.TABLES t
                 WHERE t.TABLE_TYPE = 'BASE TABLE'
                   AND LOWER(t.TABLE_SCHEMA) NOT IN ({placeholders})
                 ORDER BY t.TABLE_SCHEMA ASC, t.TABLE_NAME ASC
                """,
                SYSTEM_SCHEMAS,
            )
            unattached = [
                {"db_name": db_n, "table_name": tbl_n}
                for db_n, tbl_n in cur.fetchall()
                if ((db_n.lower(), tbl_n.lower()) if case_insensitive else (db_n, tbl_n)) not in reg_keys
            ]
            self._send_json(
                HTTPStatus.OK,
                {"registered": registered, "unattached": unattached, "schemas": schemas},
            )

    def _handle_schema(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        if not db_name or not table_name:
            raise ValueError("Query parameters 'db' and 'table' are required")

        with db_mod.connection_scope() as (_conn, cur):
            pk_col = db_mod.validate_registered_table(cur, db_name, table_name)
            columns = db_mod.get_table_columns(cur, db_name, table_name)
            self._send_json(
                HTTPStatus.OK,
                {
                    "db_name": db_name,
                    "table_name": table_name,
                    "pk_column": pk_col,
                    "columns": columns,
                },
            )

    @staticmethod
    def _attach_table(conn, cur, db_name: str, table_name: str) -> int:
        sets = db_mod.call_proc_dicts(cur, "temporal.sp_attach", (db_name, table_name))
        statements = sorted((row["step_order"], row["sql_statement"]) for s in sets for row in s)
        if not statements:
            raise RuntimeError(f"No DDL returned by sp_attach for {db_name}.{table_name}")
        for step_order, sql_stmt in statements:
            try:
                cur.execute(sql_stmt)
            except mysql_errors.DatabaseError as exc:
                raise mysql_errors.DatabaseError(
                    msg=(
                        f"Attachment failed at DDL step {step_order} for {db_name}.{table_name} "
                        f"(note: MySQL DDL commits implicitly per statement): {exc.msg or exc}"
                    ),
                    errno=exc.errno,
                    sqlstate=exc.sqlstate,
                ) from exc
        conn.commit()
        return len(statements)

    @staticmethod
    def _resolve_canonical_schema(cur, db_name: str) -> str:
        cur.execute(
            "SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA WHERE SCHEMA_NAME = %s LIMIT 1",
            (db_name,),
        )
        row = cur.fetchone()
        return str(row[0]) if row else db_name

    @staticmethod
    def _resolve_canonical_table(cur, db_name: str, table_name: str) -> tuple[str, str]:
        cur.execute(
            """
            SELECT TABLE_SCHEMA, TABLE_NAME
              FROM INFORMATION_SCHEMA.TABLES
             WHERE TABLE_SCHEMA = %s
               AND TABLE_NAME = %s
               AND TABLE_TYPE = 'BASE TABLE'
             LIMIT 1
            """,
            (db_name, table_name),
        )
        row = cur.fetchone()
        return (str(row[0]), str(row[1])) if row else (db_name, table_name)

    def _handle_create_database(self, body: dict[str, Any]) -> None:
        db_name = _validate_ident(body.get("db_name"), "database name")
        if db_name.lower() in SYSTEM_SCHEMAS:
            raise ValueError(f"Cannot create reserved schema '{db_name}'")

        with db_mod.connection_scope() as (conn, cur):
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS {db_mod.quote_ident(db_name)} "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
            db_name = self._resolve_canonical_schema(cur, db_name)
            db_mod.call_proc_dicts(cur, "temporal.sp_init_db", (db_name,))
            conn.commit()
            self._send_json(HTTPStatus.CREATED, {"db_name": db_name})

    def _handle_create_table(self, body: dict[str, Any]) -> None:
        db_name = _validate_ident(body.get("db_name"), "database name")
        if db_name.lower() in SYSTEM_SCHEMAS:
            raise ValueError(f"Cannot create tables inside reserved schema '{db_name}'")
        table_name = _validate_ident(body.get("table_name"), "table name")
        pk_column = _validate_ident(body.get("pk_column") or "id", "primary key column")
        pk_type_key = re.sub(r"\s+", " ", str(body.get("pk_type") or "INT AUTO_INCREMENT").strip().upper())
        if pk_type_key not in PK_TYPE_SQL:
            raise ValueError(f"Unsupported primary key type '{pk_type_key}'")

        raw_cols = body.get("columns")
        if not isinstance(raw_cols, list) or not raw_cols:
            raise ValueError("At least one non-PK column is required")

        col_defs = [f"{db_mod.quote_ident(pk_column)} {PK_TYPE_SQL[pk_type_key]}"]
        seen = {pk_column.lower()}
        for item in raw_cols:
            if not isinstance(item, dict):
                raise ValueError("Each column entry must be an object")
            cname = _validate_ident(item.get("name"), "column name")
            if cname.lower() in seen:
                raise ValueError(f"Duplicate column name '{cname}'")
            seen.add(cname.lower())
            ctype = _validate_col_type(item.get("type"))
            nullable_sql = "NULL" if item.get("nullable", True) else "NOT NULL"
            col_defs.append(f"{db_mod.quote_ident(cname)} {ctype} {nullable_sql}")
        col_defs.append(f"PRIMARY KEY ({db_mod.quote_ident(pk_column)})")

        raw_auto = body.get("auto_attach", True)
        if isinstance(raw_auto, str):
            auto_attach = raw_auto.strip().lower() not in ("", "0", "false", "no")
        else:
            auto_attach = bool(raw_auto)

        with db_mod.connection_scope() as (conn, cur):
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS {db_mod.quote_ident(db_name)} "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
            db_name = self._resolve_canonical_schema(cur, db_name)
            cur.execute(
                """
                SELECT COUNT(*)
                  FROM INFORMATION_SCHEMA.TABLES
                 WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
                """,
                (db_name, table_name),
            )
            if cur.fetchone()[0] > 0:
                raise ValueError(f"Table '{db_name}.{table_name}' already exists")

            ddl = (
                f"CREATE TABLE {db_mod.quote_ident(db_name)}.{db_mod.quote_ident(table_name)} "
                f"({', '.join(col_defs)}) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
            )
            cur.execute(ddl)
            db_name, table_name = self._resolve_canonical_table(cur, db_name, table_name)
            if auto_attach:
                stmt_count = self._attach_table(conn, cur, db_name, table_name)
            else:
                stmt_count = 0
                db_mod.call_proc_dicts(cur, "temporal.sp_init_db", (db_name,))
                conn.commit()
            self._send_json(
                HTTPStatus.CREATED,
                {
                    "db_name": db_name,
                    "table_name": table_name,
                    "pk_column": pk_column,
                    "attached": auto_attach,
                    "statements_executed": stmt_count,
                },
            )

    def _handle_attach(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        table_name = str(body.get("table_name", "")).strip()
        if not db_name or not table_name:
            raise ValueError("'db_name' and 'table_name' are required")

        with db_mod.connection_scope() as (conn, cur):
            db_name, table_name = self._resolve_canonical_table(cur, db_name, table_name)
            stmt_count = self._attach_table(conn, cur, db_name, table_name)
            self._send_json(
                HTTPStatus.OK,
                {
                    "db_name": db_name,
                    "table_name": table_name,
                    "statements_executed": stmt_count,
                },
            )

    def _handle_get_rows(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        branch_id = qs.get("branch", "main").strip() or "main"
        mode = qs.get("mode", "auto").strip()
        if not db_name or not table_name:
            raise ValueError("Query parameters 'db' and 'table' are required")

        with db_mod.connection_scope() as (_conn, cur):
            pk_col = db_mod.validate_registered_table(cur, db_name, table_name)
            columns = db_mod.get_table_columns(cur, db_name, table_name)
            json_cols = {c["name"] for c in columns if (c.get("data_type") or "").lower() == "json"}

            if branch_id == "main" and mode != "ledger":
                safe_db = db_mod.quote_ident(db_name)
                safe_tbl = db_mod.quote_ident(table_name)
                safe_pk = db_mod.quote_ident(pk_col)
                cur.execute(
                    f"SELECT * FROM {safe_db}.{safe_tbl} ORDER BY {safe_pk} ASC LIMIT %s",
                    (ROW_PREVIEW_LIMIT + 1,),
                )
                col_names = list(cur.column_names)
                fetched = cur.fetchall()
                truncated = len(fetched) > ROW_PREVIEW_LIMIT
                rows = [
                    db_mod.serialize_row(col_names, r, json_columns=json_cols)
                    for r in fetched[:ROW_PREVIEW_LIMIT]
                ]
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "source": "live_table",
                        "db_name": db_name,
                        "table_name": table_name,
                        "branch_id": "main",
                        "pk_column": pk_col,
                        "columns": columns,
                        "rows": rows,
                        "limit": ROW_PREVIEW_LIMIT,
                        "truncated": truncated,
                    },
                )
            else:
                sets = db_mod.call_proc_dicts(
                    cur, "temporal.sp_as_of", (db_name, table_name, branch_id, None), json_columns=json_cols
                )
                tt_rows = sets[0] if sets else []
                truncated = len(tt_rows) > ROW_PREVIEW_LIMIT
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "source": "sp_as_of",
                        "db_name": db_name,
                        "table_name": table_name,
                        "branch_id": branch_id,
                        "pk_column": pk_col,
                        "columns": columns,
                        "rows": tt_rows[:ROW_PREVIEW_LIMIT],
                        "limit": ROW_PREVIEW_LIMIT,
                        "truncated": truncated,
                    },
                )

    @staticmethod
    def _coerce_value(col_meta: dict[str, Any], raw_val: Any) -> Any:
        if raw_val == "" and col_meta["nullable"]:
            return None
        dtype = (col_meta.get("data_type") or "").lower()
        if dtype == "json":
            if isinstance(raw_val, (dict, list)):
                return _dumps_json_exact(raw_val)
            if raw_val == "" and not col_meta["nullable"]:
                raise ValueError(f"Column '{col_meta['name']}' requires valid JSON")
        if raw_val is None or not isinstance(raw_val, str):
            if dtype in ("decimal", "numeric") and isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
                return Decimal(str(raw_val))
            return raw_val
        if dtype == "tinyint" and (col_meta.get("column_type") or "").lower() == "tinyint(1)":
            lowered = raw_val.strip().lower()
            if lowered == "true":
                return 1
            if lowered == "false":
                return 0
        if dtype in ("int", "bigint", "smallint", "tinyint", "mediumint"):
            try:
                return int(raw_val)
            except ValueError:
                return raw_val
        if dtype in ("decimal", "numeric"):
            try:
                return Decimal(raw_val.strip())
            except (InvalidOperation, ValueError):
                return raw_val
        if dtype in ("float", "double"):
            try:
                return float(raw_val)
            except ValueError:
                return raw_val
        if dtype in ("datetime", "timestamp"):
            cleaned = raw_val.strip()
            if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?$", cleaned):
                return cleaned.replace("T", " ", 1)
        return raw_val

    def _prepare_write_payload(
        self, cur, db_name: str, table_name: str, payload: dict[str, Any], include_pk: bool
    ) -> tuple[str, list[str], list[Any], dict[str, dict[str, Any]]]:
        pk_col = db_mod.validate_registered_table(cur, db_name, table_name)
        meta_cols = db_mod.get_table_columns(cur, db_name, table_name)
        valid_cols = {c["name"]: c for c in meta_cols}

        cols: list[str] = []
        vals: list[Any] = []
        for key, raw_val in payload.items():
            if key not in valid_cols:
                raise ValueError(f"Unknown column '{key}' for {db_name}.{table_name}")
            if key == pk_col and not include_pk:
                continue
            col_meta = valid_cols[key]
            vals.append(self._coerce_value(col_meta, raw_val))
            cols.append(key)
        return pk_col, cols, vals, valid_cols

    def _handle_insert_row(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        table_name = str(body.get("table_name", "")).strip()
        actor = str(body.get("actor", "")).strip()
        branch_id = str(body.get("branch_id", "main")).strip() or "main"
        row_data = body.get("data")
        if not db_name or not table_name or not isinstance(row_data, dict):
            raise ValueError("'db_name', 'table_name', and object 'data' are required")

        with db_mod.connection_scope() as (conn, cur):
            pk_col, cols, vals, meta_by_name = self._prepare_write_payload(
                cur, db_name, table_name, row_data, include_pk=True
            )
            cleaned_cols, cleaned_vals = [], []
            for c, v in zip(cols, vals):
                col_meta = meta_by_name[c]
                if c == pk_col and col_meta["auto_increment"] and (v is None or v == ""):
                    continue
                if col_meta.get("default_generated") and (v is None or v == ""):
                    continue
                cleaned_cols.append(c)
                cleaned_vals.append(v)

            if branch_id != "main":
                procs = db_mod.get_installed_procedure_specs(cur)
                proc_name, param_specs = _pick_proc(procs, ("sp_branch_write",))
                if not proc_name:
                    self._send_json(
                        HTTPStatus.NOT_IMPLEMENTED,
                        {
                            "error": "sp_branch_write is not installed yet (awaiting Farhan's 04_branches.sql).",
                            "missing_procedure": "sp_branch_write",
                        },
                    )
                    return

                cur.execute(
                    "SELECT status FROM temporal.branches WHERE db_name = %s AND branch_id = %s",
                    (db_name, branch_id),
                )
                br_row = cur.fetchone()
                if not br_row:
                    raise LookupError(f"Branch '{branch_id}' does not exist for '{db_name}'")
                if br_row[0] != "ACTIVE":
                    raise ValueError(f"Cannot write to non-ACTIVE branch '{branch_id}' (status={br_row[0]})")

                snapshot = dict(zip(cleaned_cols, cleaned_vals))
                for col_name, col_meta in meta_by_name.items():
                    if col_name in snapshot or col_name == pk_col or col_meta.get("default_generated"):
                        continue
                    if col_meta.get("default") is not None:
                        snapshot[col_name] = self._coerce_value(col_meta, col_meta["default"])
                    elif col_meta.get("nullable"):
                        snapshot[col_name] = None
                    else:
                        raise ValueError(f"Column '{col_name}' is required (NOT NULL with no default)")

                pk_meta = meta_by_name[pk_col]
                if pk_col in snapshot and snapshot[pk_col] is not None and str(snapshot[pk_col]).strip() != "":
                    entity_pk = str(snapshot[pk_col]).strip()
                    call_args = _bind_proc_args(
                        proc_name,
                        param_specs,
                        {
                            "p_db_name": db_name,
                            "p_table_name": table_name,
                            "p_branch_id": branch_id,
                            "p_entity_pk": entity_pk,
                            "p_op_type": "INSERT",
                            "p_row_data": _dumps_json_exact(snapshot),
                            "p_acted_by": actor,
                        },
                        (db_name, table_name, branch_id, entity_pk, "INSERT", _dumps_json_exact(snapshot), actor),
                    )
                    db_mod.call_proc_dicts(cur, f"temporal.{proc_name}", call_args)
                    conn.commit()
                    self._send_json(HTTPStatus.CREATED, {"inserted_pk": entity_pk, "branch_id": branch_id})
                    return

                if not pk_meta["auto_increment"]:
                    raise ValueError(
                        f"Primary key '{pk_col}' is required when inserting into non-AUTO_INCREMENT table "
                        f"'{db_name}.{table_name}' on branch '{branch_id}'"
                    )

                # Guard synthetic AUTO_INCREMENT allocation across concurrent branch inserts
                lock_name = _branch_pk_lock_name(db_name, table_name)
                cur.execute("SELECT GET_LOCK(%s, 5)", (lock_name,))
                got_lock = cur.fetchone()[0]
                if got_lock != 1:
                    raise RuntimeError(f"Timed out acquiring PK lock for {db_name}.{table_name}")
                try:
                    cur.execute(
                        f"SELECT COALESCE(MAX({db_mod.quote_ident(pk_col)}), 0) "
                        f"FROM {db_mod.quote_ident(db_name)}.{db_mod.quote_ident(table_name)}"
                    )
                    live_max = int(cur.fetchone()[0] or 0)
                    cur.execute(
                        """
                        SELECT COALESCE(MAX(CAST(entity_pk AS UNSIGNED)), 0)
                          FROM temporal.ledger
                         WHERE db_name = %s AND table_name = %s AND entity_pk REGEXP '^[0-9]+$'
                        """,
                        (db_name, table_name),
                    )
                    ledger_max = int(cur.fetchone()[0] or 0)
                    next_id = max(live_max, ledger_max) + 1
                    snapshot[pk_col] = next_id
                    entity_pk = str(next_id)
                    call_args = _bind_proc_args(
                        proc_name,
                        param_specs,
                        {
                            "p_db_name": db_name,
                            "p_table_name": table_name,
                            "p_branch_id": branch_id,
                            "p_entity_pk": entity_pk,
                            "p_op_type": "INSERT",
                            "p_row_data": _dumps_json_exact(snapshot),
                            "p_acted_by": actor,
                        },
                        (db_name, table_name, branch_id, entity_pk, "INSERT", _dumps_json_exact(snapshot), actor),
                    )
                    db_mod.call_proc_dicts(cur, f"temporal.{proc_name}", call_args)
                    conn.commit()
                finally:
                    try:
                        cur.execute("SELECT RELEASE_LOCK(%s)", (lock_name,))
                        cur.fetchone()
                    except Exception:
                        pass
                self._send_json(HTTPStatus.CREATED, {"inserted_pk": entity_pk, "branch_id": branch_id})
                return

            if not cleaned_cols:
                raise ValueError("At least one column value is required for INSERT")

            cur.execute("SET @actor = %s, @branch = %s", (actor, branch_id))
            col_sql = ", ".join(db_mod.quote_ident(c) for c in cleaned_cols)
            ph_sql = ", ".join(["%s"] * len(cleaned_vals))
            sql = f"INSERT INTO {db_mod.quote_ident(db_name)}.{db_mod.quote_ident(table_name)} ({col_sql}) VALUES ({ph_sql})"
            cur.execute(sql, tuple(cleaned_vals))
            inserted_id = cur.lastrowid
            if not inserted_id:
                supplied = dict(zip(cleaned_cols, cleaned_vals))
                if pk_col in supplied and supplied[pk_col] is not None:
                    inserted_id = db_mod.serialize_value(supplied[pk_col])
            conn.commit()
            self._send_json(HTTPStatus.CREATED, {"inserted_pk": inserted_id, "branch_id": branch_id})

    def _handle_update_row(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        table_name = str(body.get("table_name", "")).strip()
        actor = str(body.get("actor", "")).strip()
        branch_id = str(body.get("branch_id", "main")).strip() or "main"
        pk_value = body.get("pk_value")
        row_data = body.get("data")
        if (
            not db_name
            or not table_name
            or pk_value is None
            or str(pk_value).strip() == ""
            or not isinstance(row_data, dict)
        ):
            raise ValueError("'db_name', 'table_name', 'pk_value', and object 'data' are required")

        with db_mod.connection_scope() as (conn, cur):
            pk_col, cols, vals, meta_by_name = self._prepare_write_payload(
                cur, db_name, table_name, row_data, include_pk=False
            )
            if not cols:
                raise ValueError("No updatable columns supplied")

            if branch_id != "main":
                procs = db_mod.get_installed_procedure_specs(cur)
                proc_name, param_specs = _pick_proc(procs, ("sp_branch_write",))
                if not proc_name:
                    self._send_json(
                        HTTPStatus.NOT_IMPLEMENTED,
                        {
                            "error": "sp_branch_write is not installed yet (awaiting Farhan's 04_branches.sql).",
                            "missing_procedure": "sp_branch_write",
                        },
                    )
                    return

                json_cols = {
                    name for name, meta in meta_by_name.items() if (meta.get("data_type") or "").lower() == "json"
                }
                sets = db_mod.call_proc_dicts(
                    cur, "temporal.sp_as_of", (db_name, table_name, branch_id, None), json_columns=json_cols
                )
                base_row: dict[str, Any] | None = None
                for r in (sets[0] if sets else []):
                    if str(r.get(pk_col)) == str(pk_value):
                        base_row = {
                            k: self._coerce_value(meta_by_name[k], v)
                            for k, v in r.items()
                            if k in meta_by_name
                        }
                        break
                if base_row is None:
                    raise LookupError(f"Row {pk_col}={pk_value} does not exist on branch '{branch_id}'")

                base_row[pk_col] = self._coerce_value(meta_by_name[pk_col], pk_value)
                for c, v in zip(cols, vals):
                    base_row[c] = v

                snap_json = _dumps_json_exact(base_row)
                call_args = _bind_proc_args(
                    proc_name,
                    param_specs,
                    {
                        "p_db_name": db_name,
                        "p_table_name": table_name,
                        "p_branch_id": branch_id,
                        "p_entity_pk": str(pk_value),
                        "p_op_type": "UPDATE",
                        "p_row_data": snap_json,
                        "p_acted_by": actor,
                    },
                    (db_name, table_name, branch_id, str(pk_value), "UPDATE", snap_json, actor),
                )
                db_mod.call_proc_dicts(cur, f"temporal.{proc_name}", call_args)
                conn.commit()
                self._send_json(HTTPStatus.OK, {"updated_rows": 1, "pk_value": pk_value, "branch_id": branch_id})
                return

            cur.execute("SET @actor = %s, @branch = %s", (actor, branch_id))
            set_sql = ", ".join(f"{db_mod.quote_ident(c)} = %s" for c in cols)
            sql = (
                f"UPDATE {db_mod.quote_ident(db_name)}.{db_mod.quote_ident(table_name)} "
                f"SET {set_sql} WHERE {db_mod.quote_ident(pk_col)} = %s"
            )
            cur.execute(sql, tuple(vals + [pk_value]))
            affected = cur.rowcount
            conn.commit()
            self._send_json(HTTPStatus.OK, {"updated_rows": affected, "pk_value": pk_value, "branch_id": branch_id})

    def _handle_delete_row(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        table_name = str(body.get("table_name", "")).strip()
        actor = str(body.get("actor", "")).strip()
        branch_id = str(body.get("branch_id", "main")).strip() or "main"
        pk_value = body.get("pk_value")
        if not db_name or not table_name or pk_value is None or str(pk_value).strip() == "":
            raise ValueError("'db_name', 'table_name', and 'pk_value' are required")

        with db_mod.connection_scope() as (conn, cur):
            pk_col = db_mod.validate_registered_table(cur, db_name, table_name)
            if branch_id != "main":
                procs = db_mod.get_installed_procedure_specs(cur)
                proc_name, param_specs = _pick_proc(procs, ("sp_branch_write",))
                if not proc_name:
                    self._send_json(
                        HTTPStatus.NOT_IMPLEMENTED,
                        {
                            "error": "sp_branch_write is not installed yet (awaiting Farhan's 04_branches.sql).",
                            "missing_procedure": "sp_branch_write",
                        },
                    )
                    return

                sets = db_mod.call_proc_dicts(
                    cur, "temporal.sp_as_of", (db_name, table_name, branch_id, None)
                )
                exists_on_branch = any(
                    str(r.get(pk_col)) == str(pk_value) for r in (sets[0] if sets else [])
                )
                if not exists_on_branch:
                    raise LookupError(f"Row {pk_col}={pk_value} does not exist on branch '{branch_id}'")

                call_args = _bind_proc_args(
                    proc_name,
                    param_specs,
                    {
                        "p_db_name": db_name,
                        "p_table_name": table_name,
                        "p_branch_id": branch_id,
                        "p_entity_pk": str(pk_value),
                        "p_op_type": "DELETE",
                        "p_row_data": None,
                        "p_acted_by": actor,
                    },
                    (db_name, table_name, branch_id, str(pk_value), "DELETE", None, actor),
                )
                db_mod.call_proc_dicts(cur, f"temporal.{proc_name}", call_args)
                conn.commit()
                self._send_json(HTTPStatus.OK, {"deleted_rows": 1, "pk_value": pk_value, "branch_id": branch_id})
                return

            cur.execute("SET @actor = %s, @branch = %s", (actor, branch_id))
            sql = (
                f"DELETE FROM {db_mod.quote_ident(db_name)}.{db_mod.quote_ident(table_name)} "
                f"WHERE {db_mod.quote_ident(pk_col)} = %s"
            )
            cur.execute(sql, (pk_value,))
            affected = cur.rowcount
            conn.commit()
            self._send_json(HTTPStatus.OK, {"deleted_rows": affected, "pk_value": pk_value, "branch_id": branch_id})

    def _handle_time_travel(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        branch_id = qs.get("branch", "main").strip() or "main"
        target_ts = _clean_ts(qs.get("ts"))
        if not db_name or not table_name:
            raise ValueError("Query parameters 'db' and 'table' are required")
        if target_ts is not None:
            if not TIMESTAMP_RE.match(target_ts):
                raise ValueError(
                    "Invalid timestamp format. Expected YYYY-MM-DD HH:MM:SS[.ffffff]."
                )
            try:
                datetime.fromisoformat(target_ts)
            except ValueError as exc:
                raise ValueError(
                    "Invalid timestamp format. Expected YYYY-MM-DD HH:MM:SS[.ffffff]."
                ) from exc

        with db_mod.connection_scope() as (_conn, cur):
            pk_col = db_mod.validate_registered_table(cur, db_name, table_name)
            columns = db_mod.get_table_columns(cur, db_name, table_name)
            json_cols = {c["name"] for c in columns if (c.get("data_type") or "").lower() == "json"}
            sets = db_mod.call_proc_dicts(
                cur, "temporal.sp_as_of", (db_name, table_name, branch_id, target_ts), json_columns=json_cols
            )
            rows = sets[0] if sets else []
            self._send_json(
                HTTPStatus.OK,
                {
                    "db_name": db_name,
                    "table_name": table_name,
                    "branch_id": branch_id,
                    "target_ts": target_ts,
                    "pk_column": pk_col,
                    "columns": columns,
                    "rows": rows,
                },
            )

    def _handle_timeline(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        entity_pk = qs.get("pk", "").strip()
        branch_id = qs.get("branch", "main").strip() or "main"
        if not db_name or not table_name or not entity_pk:
            raise ValueError("Query parameters 'db', 'table', and 'pk' are required")

        with db_mod.connection_scope() as (_conn, cur):
            db_mod.validate_registered_table(cur, db_name, table_name)
            sets = db_mod.call_proc_dicts(
                cur, "temporal.sp_history", (db_name, table_name, entity_pk, branch_id)
            )
            intervals = sets[0] if sets else []
            self._send_json(
                HTTPStatus.OK,
                {
                    "db_name": db_name,
                    "table_name": table_name,
                    "entity_pk": entity_pk,
                    "branch_id": branch_id,
                    "intervals": intervals,
                },
            )

    def _handle_verify_chain(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        if not db_name:
            raise ValueError("Query parameter 'db' is required")

        with db_mod.connection_scope() as (_conn, cur):
            sets = db_mod.call_proc_dicts(cur, "temporal.sp_verify", (db_name,))
            result = sets[0][0] if sets and sets[0] else {}
            self._send_json(HTTPStatus.OK, result)

    def _handle_ledger(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        limit = min(max(int(qs.get("limit", "50") or 50), 1), 200)
        if not db_name:
            raise ValueError("Query parameter 'db' is required")

        with db_mod.connection_scope() as (_conn, cur):
            if table_name:
                cur.execute(
                    """
                    SELECT ledger_id, db_name, table_name, entity_pk, branch_id,
                           row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash
                      FROM temporal.ledger
                     WHERE db_name = %s AND table_name = %s
                     ORDER BY ledger_id DESC
                     LIMIT %s
                    """,
                    (db_name, table_name, limit),
                )
            else:
                cur.execute(
                    """
                    SELECT ledger_id, db_name, table_name, entity_pk, branch_id,
                           row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash
                      FROM temporal.ledger
                     WHERE db_name = %s
                     ORDER BY ledger_id DESC
                     LIMIT %s
                    """,
                    (db_name, limit),
                )
            cols = list(cur.column_names)
            entries = [db_mod.serialize_row(cols, r) for r in cur.fetchall()]
            self._send_json(HTTPStatus.OK, {"db_name": db_name, "entries": entries})

    def _handle_get_branches(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        if not db_name:
            raise ValueError("Query parameter 'db' is required")

        with db_mod.connection_scope() as (_conn, cur):
            procs = db_mod.get_installed_procedure_specs(cur)
            if "sp_branches" in procs:
                call_args = _bind_proc_args(
                    "sp_branches", procs["sp_branches"], {"p_db_name": db_name}, (db_name,)
                )
                sets = db_mod.call_proc_dicts(cur, "temporal.sp_branches", call_args)
                branches = sets[0] if sets else []
            else:
                cur.execute(
                    """
                    SELECT db_name, branch_id, parent_branch_id, base_timestamp, status, created_by, created_at
                      FROM temporal.branches
                     WHERE db_name = %s
                     ORDER BY created_at ASC, branch_id ASC
                    """,
                    (db_name,),
                )
                cols = list(cur.column_names)
                branches = [db_mod.serialize_row(cols, r) for r in cur.fetchall()]
            self._send_json(HTTPStatus.OK, {"db_name": db_name, "branches": branches})

    def _handle_get_conflicts(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip() or None
        status = qs.get("status", "").strip().upper() or None
        if not db_name:
            raise ValueError("Query parameter 'db' is required")
        if status is not None and status not in {"OPEN", "RESOLVED"}:
            raise ValueError("Query parameter 'status' must be OPEN or RESOLVED")

        with db_mod.connection_scope() as (_conn, cur):
            procs = db_mod.get_installed_procedure_specs(cur)
            if "sp_conflicts" in procs:
                call_args = _bind_proc_args(
                    "sp_conflicts",
                    procs["sp_conflicts"],
                    {"p_db_name": db_name, "p_table_name": table_name, "p_status": status},
                    (db_name, table_name, status),
                )
                sets = db_mod.call_proc_dicts(cur, "temporal.sp_conflicts", call_args)
                conflicts = sets[0] if sets else []
            else:
                clauses = ["db_name = %s"]
                params: list[Any] = [db_name]
                if table_name is not None:
                    clauses.append("table_name = %s")
                    params.append(table_name)
                if status is not None:
                    clauses.append("status = %s")
                    params.append(status)
                cur.execute(
                    f"""
                    SELECT conflict_id, db_name, table_name, source_branch, target_branch,
                           entity_pk, base_snapshot, source_snapshot, target_snapshot,
                           status, resolution_choice, detected_at, resolved_at
                      FROM temporal.conflicts
                     WHERE {' AND '.join(clauses)}
                     ORDER BY detected_at DESC, conflict_id DESC
                    """,
                    tuple(params),
                )
                cols = list(cur.column_names)
                conflicts = [db_mod.serialize_row(cols, r) for r in cur.fetchall()]
            self._send_json(HTTPStatus.OK, {"db_name": db_name, "conflicts": conflicts})

    def _handle_create_branch(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        branch_id = str(body.get("branch_id", "")).strip()
        parent_branch = str(body.get("parent_branch_id", "main")).strip() or "main"
        created_by = str(body.get("created_by", "")).strip() or "web_user"
        if not db_name or not branch_id:
            raise ValueError("'db_name' and 'branch_id' are required")

        with db_mod.connection_scope() as (conn, cur):
            procs = db_mod.get_installed_procedure_specs(cur)
            proc_name, param_specs = _pick_proc(procs, ("sp_branch",))
            if not proc_name:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "error": "sp_branch is not installed in temporal yet (awaiting Farhan's 04_branches.sql).",
                        "missing_procedure": "sp_branch",
                    },
                )
                return

            args_map = {
                "p_db_name": db_name,
                "p_branch_id": branch_id,
                "p_parent_branch_id": parent_branch,
                "p_parent_branch": parent_branch,
                "p_created_by": created_by,
                "p_acted_by": created_by,
                "p_base_timestamp": _clean_ts(body.get("base_timestamp")),
            }
            call_args = _bind_proc_args(
                proc_name, param_specs, args_map, (db_name, branch_id, parent_branch, created_by)
            )
            sets = db_mod.call_proc_dicts(cur, f"temporal.{proc_name}", call_args)
            conn.commit()
            self._send_json(HTTPStatus.CREATED, {"procedure": proc_name, "results": sets})

    def _handle_close_branch(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        branch_id = str(body.get("branch_id", "")).strip()
        if not db_name or not branch_id:
            raise ValueError("'db_name' and 'branch_id' are required")

        with db_mod.connection_scope() as (conn, cur):
            procs = db_mod.get_installed_procedure_specs(cur)
            proc_name, param_specs = _pick_proc(procs, ("sp_branch_close",))
            if not proc_name:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "error": "sp_branch_close is not installed in temporal yet (awaiting Farhan's 04_branches.sql).",
                        "missing_procedure": "sp_branch_close",
                    },
                )
                return

            call_args = _bind_proc_args(
                proc_name,
                param_specs,
                {"p_db_name": db_name, "p_branch_id": branch_id},
                (db_name, branch_id),
            )
            sets = db_mod.call_proc_dicts(cur, f"temporal.{proc_name}", call_args)
            conn.commit()
            self._send_json(HTTPStatus.OK, {"procedure": proc_name, "results": sets})

    def _handle_diff(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        source_branch = qs.get("source", "").strip()
        target_branch = qs.get("target", "main").strip() or "main"
        if not db_name or not table_name or not source_branch:
            raise ValueError("Query parameters 'db', 'table', and 'source' are required")

        with db_mod.connection_scope() as (_conn, cur):
            procs = db_mod.get_installed_procedure_specs(cur)
            proc_name, param_specs = _pick_proc(procs, ("sp_diff",))
            if not proc_name:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "error": "sp_diff is not installed in temporal yet (awaiting Farhan's 05_merge.sql).",
                        "missing_procedure": "sp_diff",
                    },
                )
                return

            args_map = {
                "p_db_name": db_name,
                "p_table_name": table_name,
                "p_source_branch": source_branch,
                "p_target_branch": target_branch,
            }
            call_args = _bind_proc_args(
                proc_name, param_specs, args_map, (db_name, table_name, source_branch, target_branch)
            )
            sets = db_mod.call_proc_dicts(cur, f"temporal.{proc_name}", call_args)
            self._send_json(HTTPStatus.OK, {"procedure": proc_name, "rows": sets[0] if sets else []})

    def _handle_merge_branch(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        table_name = str(body.get("table_name", "")).strip()
        source_branch = str(body.get("source_branch", "")).strip()
        target_branch = str(body.get("target_branch", "main")).strip() or "main"
        acted_by = str(body.get("actor", "")).strip() or "web_user"
        if not db_name or not source_branch:
            raise ValueError("'db_name' and 'source_branch' are required")

        with db_mod.connection_scope() as (conn, cur):
            procs = db_mod.get_installed_procedure_specs(cur)
            proc_name, param_specs = _pick_proc(procs, ("sp_merge",))
            if not proc_name:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "error": "sp_merge is not installed in temporal yet (awaiting Farhan's 05_merge.sql).",
                        "missing_procedure": "sp_merge",
                    },
                )
                return

            args_map = {
                "p_db_name": db_name,
                "p_table_name": table_name or None,
                "p_source_branch": source_branch,
                "p_target_branch": target_branch,
                "p_acted_by": acted_by,
                "p_merged_by": acted_by,
            }
            call_args = _bind_proc_args(
                proc_name, param_specs, args_map, (db_name, table_name, source_branch, target_branch, acted_by)
            )
            sets = db_mod.call_proc_dicts(cur, f"temporal.{proc_name}", call_args)
            conn.commit()
            self._send_json(HTTPStatus.OK, {"procedure": proc_name, "results": sets})

    def _handle_resolve_conflict(self, body: dict[str, Any]) -> None:
        conflict_id = body.get("conflict_id")
        choice = str(body.get("resolution_choice", "")).strip().upper()
        manual_json = body.get("manual_snapshot")
        acted_by = str(body.get("actor", "")).strip() or "web_user"
        if (
            conflict_id is None
            or isinstance(conflict_id, bool)
            or choice not in {"SOURCE", "TARGET", "MANUAL"}
        ):
            raise ValueError("'conflict_id' and 'resolution_choice' (SOURCE|TARGET|MANUAL) are required")
        try:
            cid = int(conflict_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("'conflict_id' must be a positive integer") from exc
        if cid < 1:
            raise ValueError("'conflict_id' must be >= 1")

        manual_str: str | None = None
        if choice == "MANUAL":
            if isinstance(manual_json, dict):
                manual_str = _dumps_json_exact(manual_json)
            elif isinstance(manual_json, str) and manual_json.strip():
                try:
                    parsed_manual = json.loads(manual_json)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"'manual_snapshot' must be valid JSON: {exc}") from exc
                if not isinstance(parsed_manual, dict):
                    raise ValueError("'manual_snapshot' must be a JSON object")
                manual_str = _dumps_json_exact(parsed_manual)
            else:
                raise ValueError("'manual_snapshot' must be a non-null JSON object when resolution_choice is MANUAL")

        with db_mod.connection_scope() as (conn, cur):
            procs = db_mod.get_installed_procedure_specs(cur)
            proc_name, param_specs = _pick_proc(procs, ("sp_resolve",))
            if not proc_name:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "error": "sp_resolve is not installed in temporal yet (awaiting Farhan's 05_merge.sql).",
                        "missing_procedure": "sp_resolve",
                    },
                )
                return

            args_map = {
                "p_conflict_id": cid,
                "p_resolution_choice": choice,
                "p_choice": choice,
                "p_manual_snapshot": manual_str,
                "p_acted_by": acted_by,
            }
            call_args = _bind_proc_args(
                proc_name, param_specs, args_map, (cid, choice, manual_str, acted_by)
            )
            sets = db_mod.call_proc_dicts(cur, f"temporal.{proc_name}", call_args)
            conn.commit()
            self._send_json(HTTPStatus.OK, {"procedure": proc_name, "results": sets})


def run_server(host: str | None = None, port: int | None = None) -> None:
    """Start the HTTP server."""
    db_mod.load_dotenv()
    bind_host = host or os.environ.get("API_HOST", "127.0.0.1") or "127.0.0.1"
    bind_port = port if port is not None else db_mod._parse_int_env("API_PORT", 8000)
    server = TemporalHTTPServer((bind_host, bind_port), TemporalHandler)
    print(f"Temporal Engine API + UI running at http://{bind_host}:{bind_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Temporal Engine server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    run_server()

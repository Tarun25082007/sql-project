#!/usr/bin/env python3
"""Thin, ORM-free HTTP/JSON API server and static UI host for temporal_engine."""

from __future__ import annotations

import json
import mimetypes
import os
import sys
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from mysql.connector import errors as mysql_errors

# Ensure sibling imports work whether invoked via `python backend/app.py` or `-m`
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import db as db_mod  # noqa: E402


FRONTEND_DIR = BACKEND_DIR.parent / "frontend"
SYSTEM_SCHEMAS = {"temporal_engine", "mysql", "information_schema", "performance_schema", "sys"}


def _clean_ts(raw_ts: str | None) -> str | None:
    if not raw_ts:
        return None
    val = raw_ts.strip().replace("T", " ")
    if val.endswith("Z"):
        val = val[:-1]
    return val or None


def _pick_proc(procs: dict[str, list[str]], candidates: tuple[str, ...]) -> tuple[str | None, list[str]]:
    for name in candidates:
        if name in procs:
            return name, procs[name]
    return None, []


class TemporalHandler(BaseHTTPRequestHandler):
    """REST JSON API + static asset handler."""

    server_version = "TemporalEngineAPI/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"[API] {self.address_string()} - {format % args}\n")

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    def _serve_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/") or "index.html"
        target = (FRONTEND_DIR / clean).resolve()
        if not str(target).startswith(str(FRONTEND_DIR.resolve())) or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Static asset not found"})
            return
        mime, _ = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = {k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}

        if not path.startswith("/api/"):
            self._serve_static(path)
            return

        try:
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
        except LookupError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except mysql_errors.DatabaseError as exc:
            status = HTTPStatus.UNPROCESSABLE_ENTITY if exc.sqlstate == "45000" else HTTPStatus.BAD_REQUEST
            self._send_json(status, {"error": exc.msg or str(exc), "sqlstate": exc.sqlstate})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_POST(self) -> None:
        self._dispatch_mutation("POST")

    def do_PUT(self) -> None:
        self._dispatch_mutation("PUT")

    def do_DELETE(self) -> None:
        self._dispatch_mutation("DELETE")

    def _dispatch_mutation(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json_body()
            if path == "/api/attach" and method == "POST":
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
        except LookupError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except mysql_errors.DatabaseError as exc:
            status = HTTPStatus.UNPROCESSABLE_ENTITY if exc.sqlstate == "45000" else HTTPStatus.BAD_REQUEST
            self._send_json(status, {"error": exc.msg or str(exc), "sqlstate": exc.sqlstate})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------
    def _handle_health(self) -> None:
        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            cur.execute("SELECT VERSION(), CURRENT_TIMESTAMP(6)")
            ver, now_ts = cur.fetchone()
            procs = db_mod.get_installed_procedures(cur)
            branch_proc, _ = _pick_proc(procs, ("sp_create_branch", "sp_branch_create"))
            branch_close_proc, _ = _pick_proc(procs, ("sp_close_branch",))
            branch_list_proc, _ = _pick_proc(procs, ("sp_list_branches",))
            branch_write_proc, _ = _pick_proc(procs, ("sp_record_branch_change",))
            diff_proc, _ = _pick_proc(procs, ("sp_diff_branches", "sp_branch_diff", "sp_diff"))
            merge_proc, _ = _pick_proc(procs, ("sp_merge_branch", "sp_branch_merge", "sp_merge"))
            conflicts_list_proc, _ = _pick_proc(procs, ("sp_list_conflicts",))
            resolve_proc, _ = _pick_proc(procs, ("sp_resolve_conflict", "sp_resolve_merge_conflict"))

            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "mysql_version": ver,
                    "server_time": db_mod.serialize_value(now_ts),
                    "installed_procedures": sorted(procs.keys()),
                    "capabilities": {
                        "core_temporal_engine": all(
                            p in procs
                            for p in (
                                "sp_init_database",
                                "sp_generate_attach_sql",
                                "sp_time_travel",
                                "sp_record_timeline",
                                "sp_verify_audit_chain",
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
            )
        finally:
            cur.close()
            conn.close()

    def _handle_databases(self) -> None:
        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                SELECT db_name, table_name, pk_column, registered_at
                  FROM temporal_engine.registered_tables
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

            cur.execute(
                """
                SELECT t.TABLE_SCHEMA, t.TABLE_NAME
                  FROM INFORMATION_SCHEMA.TABLES t
                 WHERE t.TABLE_TYPE = 'BASE TABLE'
                   AND LOWER(t.TABLE_SCHEMA) NOT IN ('temporal_engine', 'mysql', 'information_schema', 'performance_schema', 'sys')
                 ORDER BY t.TABLE_SCHEMA ASC, t.TABLE_NAME ASC
                """
            )
            unattached = [
                {"db_name": db_n, "table_name": tbl_n}
                for db_n, tbl_n in cur.fetchall()
                if (db_n, tbl_n) not in reg_set
            ]
            self._send_json(HTTPStatus.OK, {"registered": registered, "unattached": unattached})
        finally:
            cur.close()
            conn.close()

    def _handle_schema(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        if not db_name or not table_name:
            raise ValueError("Query parameters 'db' and 'table' are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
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
        finally:
            cur.close()
            conn.close()

    def _handle_attach(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        table_name = str(body.get("table_name", "")).strip()
        if not db_name or not table_name:
            raise ValueError("'db_name' and 'table_name' are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            sets = db_mod.call_proc_dicts(cur, "temporal_engine.sp_generate_attach_sql", (db_name, table_name))
            statements = sorted((row["step_order"], row["sql_statement"]) for s in sets for row in s)
            if not statements:
                raise RuntimeError(f"No DDL returned by sp_generate_attach_sql for {db_name}.{table_name}")
            for _step, sql_stmt in statements:
                cur.execute(sql_stmt)
            conn.commit()
            self._send_json(
                HTTPStatus.OK,
                {
                    "db_name": db_name,
                    "table_name": table_name,
                    "statements_executed": len(statements),
                },
            )
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()

    def _handle_get_rows(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        branch_id = qs.get("branch", "main").strip() or "main"
        mode = qs.get("mode", "auto").strip()
        if not db_name or not table_name:
            raise ValueError("Query parameters 'db' and 'table' are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            pk_col = db_mod.validate_registered_table(cur, db_name, table_name)
            columns = db_mod.get_table_columns(cur, db_name, table_name)

            if branch_id == "main" and mode != "ledger":
                safe_db = db_mod.quote_ident(db_name)
                safe_tbl = db_mod.quote_ident(table_name)
                safe_pk = db_mod.quote_ident(pk_col)
                cur.execute(f"SELECT * FROM {safe_db}.{safe_tbl} ORDER BY {safe_pk} ASC LIMIT 250")
                col_names = list(cur.column_names)
                rows = [db_mod.serialize_row(col_names, r) for r in cur.fetchall()]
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
                    },
                )
            else:
                sets = db_mod.call_proc_dicts(
                    cur, "temporal_engine.sp_time_travel", (db_name, table_name, branch_id, None)
                )
                tt_rows = sets[0] if sets else []
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "source": "sp_time_travel",
                        "db_name": db_name,
                        "table_name": table_name,
                        "branch_id": branch_id,
                        "pk_column": pk_col,
                        "columns": columns,
                        "rows": tt_rows,
                    },
                )
        finally:
            cur.close()
            conn.close()

    @staticmethod
    def _coerce_value(col_meta: dict[str, Any], raw_val: Any) -> Any:
        if raw_val == "" and col_meta["nullable"]:
            return None
        if raw_val is None or not isinstance(raw_val, str):
            return raw_val
        dtype = (col_meta.get("data_type") or "").lower()
        if dtype in ("int", "bigint", "smallint", "tinyint", "mediumint"):
            try:
                return int(raw_val)
            except ValueError:
                return raw_val
        if dtype in ("decimal", "numeric", "float", "double"):
            try:
                return float(raw_val)
            except ValueError:
                return raw_val
        return raw_val

    def _prepare_write_payload(
        self, cur, db_name: str, table_name: str, payload: dict[str, Any], include_pk: bool
    ) -> tuple[str, list[str], list[Any]]:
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
        return pk_col, cols, vals

    def _handle_insert_row(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        table_name = str(body.get("table_name", "")).strip()
        actor = str(body.get("actor", "")).strip()
        branch_id = str(body.get("branch_id", "main")).strip() or "main"
        row_data = body.get("data")
        if not db_name or not table_name or not isinstance(row_data, dict):
            raise ValueError("'db_name', 'table_name', and object 'data' are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            pk_col, cols, vals = self._prepare_write_payload(cur, db_name, table_name, row_data, include_pk=True)
            meta_by_name = {c["name"]: c for c in db_mod.get_table_columns(cur, db_name, table_name)}
            cleaned_cols, cleaned_vals = [], []
            for c, v in zip(cols, vals):
                if c == pk_col and meta_by_name[c]["auto_increment"] and (v is None or v == ""):
                    continue
                cleaned_cols.append(c)
                cleaned_vals.append(v)

            if branch_id != "main":
                procs = db_mod.get_installed_procedures(cur)
                if "sp_record_branch_change" not in procs:
                    self._send_json(
                        HTTPStatus.NOT_IMPLEMENTED,
                        {
                            "error": "sp_record_branch_change is not installed yet (awaiting Farhan's 04_branch_sps.sql).",
                            "missing_procedure": "sp_record_branch_change",
                        },
                    )
                    return

                snapshot = dict(zip(cleaned_cols, cleaned_vals))
                if pk_col in snapshot and str(snapshot[pk_col]).strip() != "":
                    entity_pk = str(snapshot[pk_col]).strip()
                else:
                    cur.execute(
                        f"SELECT COALESCE(MAX({db_mod.quote_ident(pk_col)}), 0) FROM {db_mod.quote_ident(db_name)}.{db_mod.quote_ident(table_name)}"
                    )
                    live_max = int(cur.fetchone()[0] or 0)
                    cur.execute(
                        """
                        SELECT COALESCE(MAX(CAST(entity_pk AS UNSIGNED)), 0)
                          FROM temporal_engine.audit_ledger
                         WHERE db_name = %s AND table_name = %s AND entity_pk REGEXP '^[0-9]+$'
                        """,
                        (db_name, table_name),
                    )
                    ledger_max = int(cur.fetchone()[0] or 0)
                    next_id = max(live_max, ledger_max) + 1
                    snapshot[pk_col] = next_id
                    entity_pk = str(next_id)

                db_mod.call_proc_dicts(
                    cur,
                    "temporal_engine.sp_record_branch_change",
                    (db_name, table_name, branch_id, entity_pk, "INSERT", json.dumps(snapshot), actor),
                )
                conn.commit()
                self._send_json(HTTPStatus.CREATED, {"inserted_pk": entity_pk, "branch_id": branch_id})
                return

            if not cleaned_cols:
                raise ValueError("At least one column value is required for INSERT")

            cur.execute("SET @temporal_actor = %s, @temporal_branch = %s", (actor, branch_id))
            col_sql = ", ".join(db_mod.quote_ident(c) for c in cleaned_cols)
            ph_sql = ", ".join(["%s"] * len(cleaned_vals))
            sql = f"INSERT INTO {db_mod.quote_ident(db_name)}.{db_mod.quote_ident(table_name)} ({col_sql}) VALUES ({ph_sql})"
            cur.execute(sql, tuple(cleaned_vals))
            inserted_id = cur.lastrowid
            conn.commit()
            self._send_json(HTTPStatus.CREATED, {"inserted_pk": inserted_id, "branch_id": branch_id})
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()

    def _handle_update_row(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        table_name = str(body.get("table_name", "")).strip()
        actor = str(body.get("actor", "")).strip()
        branch_id = str(body.get("branch_id", "main")).strip() or "main"
        pk_value = body.get("pk_value")
        row_data = body.get("data")
        if not db_name or not table_name or pk_value is None or not isinstance(row_data, dict):
            raise ValueError("'db_name', 'table_name', 'pk_value', and object 'data' are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            pk_col, cols, vals = self._prepare_write_payload(cur, db_name, table_name, row_data, include_pk=False)
            if not cols:
                raise ValueError("No updatable columns supplied")

            if branch_id != "main":
                procs = db_mod.get_installed_procedures(cur)
                if "sp_record_branch_change" not in procs:
                    self._send_json(
                        HTTPStatus.NOT_IMPLEMENTED,
                        {
                            "error": "sp_record_branch_change is not installed yet (awaiting Farhan's 04_branch_sps.sql).",
                            "missing_procedure": "sp_record_branch_change",
                        },
                    )
                    return

                sets = db_mod.call_proc_dicts(
                    cur, "temporal_engine.sp_time_travel", (db_name, table_name, branch_id, None)
                )
                base_row: dict[str, Any] = {}
                for r in (sets[0] if sets else []):
                    if str(r.get("entity_pk")) == str(pk_value) and isinstance(r.get("row_data"), dict):
                        base_row = dict(r["row_data"])
                        break
                meta_by_name = {c["name"]: c for c in db_mod.get_table_columns(cur, db_name, table_name)}
                base_row[pk_col] = self._coerce_value(meta_by_name[pk_col], pk_value)
                for c, v in zip(cols, vals):
                    base_row[c] = v

                db_mod.call_proc_dicts(
                    cur,
                    "temporal_engine.sp_record_branch_change",
                    (db_name, table_name, branch_id, str(pk_value), "UPDATE", json.dumps(base_row), actor),
                )
                conn.commit()
                self._send_json(HTTPStatus.OK, {"updated_rows": 1, "pk_value": pk_value, "branch_id": branch_id})
                return

            cur.execute("SET @temporal_actor = %s, @temporal_branch = %s", (actor, branch_id))
            set_sql = ", ".join(f"{db_mod.quote_ident(c)} = %s" for c in cols)
            sql = (
                f"UPDATE {db_mod.quote_ident(db_name)}.{db_mod.quote_ident(table_name)} "
                f"SET {set_sql} WHERE {db_mod.quote_ident(pk_col)} = %s"
            )
            cur.execute(sql, tuple(vals + [pk_value]))
            affected = cur.rowcount
            conn.commit()
            self._send_json(HTTPStatus.OK, {"updated_rows": affected, "pk_value": pk_value, "branch_id": branch_id})
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()

    def _handle_delete_row(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        table_name = str(body.get("table_name", "")).strip()
        actor = str(body.get("actor", "")).strip()
        branch_id = str(body.get("branch_id", "main")).strip() or "main"
        pk_value = body.get("pk_value")
        if not db_name or not table_name or pk_value is None:
            raise ValueError("'db_name', 'table_name', and 'pk_value' are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            pk_col = db_mod.validate_registered_table(cur, db_name, table_name)
            if branch_id != "main":
                procs = db_mod.get_installed_procedures(cur)
                if "sp_record_branch_change" not in procs:
                    self._send_json(
                        HTTPStatus.NOT_IMPLEMENTED,
                        {
                            "error": "sp_record_branch_change is not installed yet (awaiting Farhan's 04_branch_sps.sql).",
                            "missing_procedure": "sp_record_branch_change",
                        },
                    )
                    return
                db_mod.call_proc_dicts(
                    cur,
                    "temporal_engine.sp_record_branch_change",
                    (db_name, table_name, branch_id, str(pk_value), "DELETE", None, actor),
                )
                conn.commit()
                self._send_json(HTTPStatus.OK, {"deleted_rows": 1, "pk_value": pk_value, "branch_id": branch_id})
                return

            cur.execute("SET @temporal_actor = %s, @temporal_branch = %s", (actor, branch_id))
            sql = (
                f"DELETE FROM {db_mod.quote_ident(db_name)}.{db_mod.quote_ident(table_name)} "
                f"WHERE {db_mod.quote_ident(pk_col)} = %s"
            )
            cur.execute(sql, (pk_value,))
            affected = cur.rowcount
            conn.commit()
            self._send_json(HTTPStatus.OK, {"deleted_rows": affected, "pk_value": pk_value, "branch_id": branch_id})
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()

    def _handle_time_travel(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        branch_id = qs.get("branch", "main").strip() or "main"
        target_ts = _clean_ts(qs.get("ts"))
        if not db_name or not table_name:
            raise ValueError("Query parameters 'db' and 'table' are required")
        if target_ts is not None:
            try:
                datetime.fromisoformat(target_ts)
            except ValueError as exc:
                raise ValueError(
                    "Invalid timestamp format. Expected YYYY-MM-DD HH:MM:SS[.ffffff]."
                ) from exc

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            pk_col = db_mod.validate_registered_table(cur, db_name, table_name)
            sets = db_mod.call_proc_dicts(
                cur, "temporal_engine.sp_time_travel", (db_name, table_name, branch_id, target_ts)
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
                    "rows": rows,
                },
            )
        finally:
            cur.close()
            conn.close()

    def _handle_timeline(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        entity_pk = qs.get("pk", "").strip()
        branch_id = qs.get("branch", "main").strip() or "main"
        if not db_name or not table_name or not entity_pk:
            raise ValueError("Query parameters 'db', 'table', and 'pk' are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            db_mod.validate_registered_table(cur, db_name, table_name)
            sets = db_mod.call_proc_dicts(
                cur, "temporal_engine.sp_record_timeline", (db_name, table_name, entity_pk, branch_id)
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
        finally:
            cur.close()
            conn.close()

    def _handle_verify_chain(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        if not db_name:
            raise ValueError("Query parameter 'db' is required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            sets = db_mod.call_proc_dicts(cur, "temporal_engine.sp_verify_audit_chain", (db_name,))
            result = sets[0][0] if sets and sets[0] else {}
            self._send_json(HTTPStatus.OK, result)
        finally:
            cur.close()
            conn.close()

    def _handle_ledger(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        limit = min(max(int(qs.get("limit", "50") or 50), 1), 200)
        if not db_name:
            raise ValueError("Query parameter 'db' is required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            if table_name:
                cur.execute(
                    """
                    SELECT ledger_id, db_name, table_name, entity_pk, branch_id,
                           row_data, op_type, acted_by, valid_from, prev_row_hash, row_hash
                      FROM temporal_engine.audit_ledger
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
                      FROM temporal_engine.audit_ledger
                     WHERE db_name = %s
                     ORDER BY ledger_id DESC
                     LIMIT %s
                    """,
                    (db_name, limit),
                )
            cols = list(cur.column_names)
            entries = [db_mod.serialize_row(cols, r) for r in cur.fetchall()]
            self._send_json(HTTPStatus.OK, {"db_name": db_name, "entries": entries})
        finally:
            cur.close()
            conn.close()

    def _handle_get_branches(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        if not db_name:
            raise ValueError("Query parameter 'db' is required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            procs = db_mod.get_installed_procedures(cur)
            if "sp_list_branches" in procs:
                sets = db_mod.call_proc_dicts(cur, "temporal_engine.sp_list_branches", (db_name,))
                branches = sets[0] if sets else []
            else:
                cur.execute(
                    """
                    SELECT db_name, branch_id, parent_branch_id, base_timestamp, status, created_by, created_at
                      FROM temporal_engine.branches
                     WHERE db_name = %s
                     ORDER BY created_at ASC, branch_id ASC
                    """,
                    (db_name,),
                )
                cols = list(cur.column_names)
                branches = [db_mod.serialize_row(cols, r) for r in cur.fetchall()]
            self._send_json(HTTPStatus.OK, {"db_name": db_name, "branches": branches})
        finally:
            cur.close()
            conn.close()

    def _handle_get_conflicts(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        if not db_name:
            raise ValueError("Query parameter 'db' is required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            procs = db_mod.get_installed_procedures(cur)
            if "sp_list_conflicts" in procs:
                sets = db_mod.call_proc_dicts(cur, "temporal_engine.sp_list_conflicts", (db_name, None, None))
                conflicts = sets[0] if sets else []
            else:
                cur.execute(
                    """
                    SELECT conflict_id, db_name, table_name, source_branch, target_branch,
                           entity_pk, base_snapshot, source_snapshot, target_snapshot,
                           status, resolution_choice, detected_at, resolved_at
                      FROM temporal_engine.merge_conflicts
                     WHERE db_name = %s
                     ORDER BY detected_at DESC, conflict_id DESC
                    """,
                    (db_name,),
                )
                cols = list(cur.column_names)
                conflicts = [db_mod.serialize_row(cols, r) for r in cur.fetchall()]
            self._send_json(HTTPStatus.OK, {"db_name": db_name, "conflicts": conflicts})
        finally:
            cur.close()
            conn.close()

    def _handle_create_branch(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        branch_id = str(body.get("branch_id", "")).strip()
        parent_branch = str(body.get("parent_branch_id", "main")).strip() or "main"
        created_by = str(body.get("created_by", "")).strip() or "web_user"
        if not db_name or not branch_id:
            raise ValueError("'db_name' and 'branch_id' are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            procs = db_mod.get_installed_procedures(cur)
            proc_name, params = _pick_proc(procs, ("sp_create_branch", "sp_branch_create"))
            if not proc_name:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "error": "sp_create_branch is not installed in temporal_engine yet (awaiting Farhan's 04_branch_sps.sql).",
                        "missing_procedure": "sp_create_branch",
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
            call_args = tuple(args_map.get(p) for p in params) if params else (db_name, branch_id, parent_branch, created_by)
            sets = db_mod.call_proc_dicts(cur, f"temporal_engine.{proc_name}", call_args)
            conn.commit()
            self._send_json(HTTPStatus.CREATED, {"procedure": proc_name, "results": sets})
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()

    def _handle_close_branch(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        branch_id = str(body.get("branch_id", "")).strip()
        if not db_name or not branch_id:
            raise ValueError("'db_name' and 'branch_id' are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            procs = db_mod.get_installed_procedures(cur)
            proc_name, _ = _pick_proc(procs, ("sp_close_branch",))
            if not proc_name:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "error": "sp_close_branch is not installed in temporal_engine yet (awaiting Farhan's 04_branch_sps.sql).",
                        "missing_procedure": "sp_close_branch",
                    },
                )
                return

            sets = db_mod.call_proc_dicts(cur, f"temporal_engine.{proc_name}", (db_name, branch_id))
            conn.commit()
            self._send_json(HTTPStatus.OK, {"procedure": proc_name, "results": sets})
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()

    def _handle_diff(self, qs: dict[str, str]) -> None:
        db_name = qs.get("db", "").strip()
        table_name = qs.get("table", "").strip()
        source_branch = qs.get("source", "").strip()
        target_branch = qs.get("target", "main").strip() or "main"
        if not db_name or not table_name or not source_branch:
            raise ValueError("Query parameters 'db', 'table', and 'source' are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            procs = db_mod.get_installed_procedures(cur)
            proc_name, params = _pick_proc(procs, ("sp_branch_diff", "sp_diff_branches", "sp_diff"))
            if not proc_name:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "error": "Branch diff stored procedure is not installed in temporal_engine yet (awaiting Farhan's 05_diff_merge_sps.sql).",
                        "missing_procedure": "sp_branch_diff",
                    },
                )
                return

            args_map = {
                "p_db_name": db_name,
                "p_table_name": table_name,
                "p_source_branch": source_branch,
                "p_target_branch": target_branch,
            }
            call_args = tuple(args_map.get(p) for p in params) if params else (db_name, table_name, source_branch, target_branch)
            sets = db_mod.call_proc_dicts(cur, f"temporal_engine.{proc_name}", call_args)
            self._send_json(HTTPStatus.OK, {"procedure": proc_name, "rows": sets[0] if sets else []})
        finally:
            cur.close()
            conn.close()

    def _handle_merge_branch(self, body: dict[str, Any]) -> None:
        db_name = str(body.get("db_name", "")).strip()
        table_name = str(body.get("table_name", "")).strip()
        source_branch = str(body.get("source_branch", "")).strip()
        target_branch = str(body.get("target_branch", "main")).strip() or "main"
        acted_by = str(body.get("actor", "")).strip() or "web_user"
        if not db_name or not source_branch:
            raise ValueError("'db_name' and 'source_branch' are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            procs = db_mod.get_installed_procedures(cur)
            proc_name, params = _pick_proc(procs, ("sp_merge_branch", "sp_branch_merge", "sp_merge"))
            if not proc_name:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "error": "sp_merge_branch is not installed in temporal_engine yet (awaiting Farhan's 05_diff_merge_sps.sql).",
                        "missing_procedure": "sp_merge_branch",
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
            call_args = tuple(args_map.get(p) for p in params) if params else (db_name, table_name, source_branch, target_branch, acted_by)
            sets = db_mod.call_proc_dicts(cur, f"temporal_engine.{proc_name}", call_args)
            conn.commit()
            self._send_json(HTTPStatus.OK, {"procedure": proc_name, "results": sets})
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()

    def _handle_resolve_conflict(self, body: dict[str, Any]) -> None:
        conflict_id = body.get("conflict_id")
        choice = str(body.get("resolution_choice", "")).strip().upper()
        manual_json = body.get("manual_snapshot")
        acted_by = str(body.get("actor", "")).strip() or "web_user"
        if conflict_id is None or choice not in {"SOURCE", "TARGET", "MANUAL"}:
            raise ValueError("'conflict_id' and 'resolution_choice' (SOURCE|TARGET|MANUAL) are required")

        conn = db_mod.get_connection()
        cur = conn.cursor()
        try:
            procs = db_mod.get_installed_procedures(cur)
            proc_name, params = _pick_proc(procs, ("sp_resolve_conflict", "sp_resolve_merge_conflict"))
            if not proc_name:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "error": "sp_resolve_conflict is not installed in temporal_engine yet (awaiting Farhan's 05_diff_merge_sps.sql).",
                        "missing_procedure": "sp_resolve_conflict",
                    },
                )
                return

            manual_str = json.dumps(manual_json) if isinstance(manual_json, (dict, list)) else manual_json
            args_map = {
                "p_conflict_id": int(conflict_id),
                "p_resolution_choice": choice,
                "p_choice": choice,
                "p_manual_snapshot": manual_str,
                "p_acted_by": acted_by,
            }
            call_args = tuple(args_map.get(p) for p in params) if params else (int(conflict_id), choice, manual_str, acted_by)
            sets = db_mod.call_proc_dicts(cur, f"temporal_engine.{proc_name}", call_args)
            conn.commit()
            self._send_json(HTTPStatus.OK, {"procedure": proc_name, "results": sets})
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()


def run_server(host: str | None = None, port: int | None = None) -> None:
    """Start the HTTP server."""
    db_mod.load_dotenv()
    bind_host = host or os.environ.get("API_HOST", "127.0.0.1")
    bind_port = port or int(os.environ.get("API_PORT", "8000"))
    server = ThreadingHTTPServer((bind_host, bind_port), TemporalHandler)
    print(f"Temporal Engine API + UI running at http://{bind_host}:{bind_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Temporal Engine server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    run_server()

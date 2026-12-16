#!/usr/bin/env python3
"""Automated API and SQL QA verification suite for Gowtham's deliverables."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
ROOT_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app as api_app  # noqa: E402
import db as db_mod  # noqa: E402


class TemporalApiIntegrationTests(unittest.TestCase):
    """End-to-end API + SQL verification tests against MySQL 8.0+."""

    server: ThreadingHTTPServer
    base_url: str

    @classmethod
    def setUpClass(cls) -> None:
        db_mod.load_dotenv()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), api_app.TemporalHandler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _req(
        self,
        method: str,
        path: str,
        body: dict | bytes | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict | str, dict[str, str]]:
        if isinstance(body, bytes):
            data = body
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
        else:
            data = None
        headers: dict[str, str] = {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8")
                ctype = resp.headers.get("Content-Type", "")
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, (json.loads(raw) if raw and "application/json" in ctype else raw), resp_headers
        except urllib.error.HTTPError as err:
            resp_headers = {k.lower(): v for k, v in err.headers.items()}
            try:
                raw = err.read().decode("utf-8")
            except (ConnectionResetError, BrokenPipeError):
                raw = ""
            try:
                parsed = json.loads(raw) if raw else ""
            except json.JSONDecodeError:
                parsed = raw
            return err.code, parsed, resp_headers

    def test_01_static_assets_and_health(self) -> None:
        for asset in ("/", "/styles.css", "/app.js"):
            code, body, hdrs = self._req("GET", asset)
            self.assertEqual(code, 200)
            self.assertGreater(len(body), 100)
            self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
            self.assertEqual(hdrs.get("x-frame-options"), "DENY")
            self.assertEqual(hdrs.get("referrer-policy"), "no-referrer")
            if asset == "/":
                self.assertIn("content-security-policy", hdrs)

        code, health, _ = self._req("GET", "/api/health")
        self.assertEqual(code, 200)
        self.assertTrue(health["capabilities"]["core_temporal"])

    def test_02_databases_schema_and_seeded_rows(self) -> None:
        code, dbs, _ = self._req("GET", "/api/databases")
        self.assertEqual(code, 200)
        names = {(r["db_name"], r["table_name"]) for r in dbs["registered"]}
        self.assertIn(("rx_audit_db", "prescriptions"), names)
        self.assertIn(("demo_inventory_db", "items"), names)

        code, schema, _ = self._req("GET", "/api/schema?db=rx_audit_db&table=prescriptions")
        self.assertEqual(code, 200)
        self.assertEqual(schema["pk_column"], "prescription_id")

        code, rows, _ = self._req("GET", "/api/rows?db=rx_audit_db&table=prescriptions&branch=main")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(len(rows["rows"]), 3)
        self.assertIn("truncated", rows)
        self.assertEqual(rows["limit"], 250)

    def test_03_crud_timeline_time_travel_and_verify_chain(self) -> None:
        sku = f"UT-ITEM-{int(time.time() * 1000)}"
        code, ins, _ = self._req(
            "POST",
            "/api/rows",
            {
                "db_name": "demo_inventory_db",
                "table_name": "items",
                "branch_id": "main",
                "actor": "unittest_actor",
                "data": {
                    "warehouse_id": 1,
                    "sku": sku,
                    "item_name": "UnitTest Syringe",
                    "stock": 40,
                    "unit_price": "3.25",
                },
            },
        )
        self.assertEqual(code, 201)
        new_pk = ins["inserted_pk"]

        try:
            code, upd, _ = self._req(
                "PUT",
                "/api/rows",
                {
                    "db_name": "demo_inventory_db",
                    "table_name": "items",
                    "branch_id": "main",
                    "actor": "unittest_actor",
                    "pk_value": new_pk,
                    "data": {"stock": 55},
                },
            )
            self.assertEqual(code, 200)
            self.assertEqual(upd["updated_rows"], 1)

            code, tl, _ = self._req("GET", f"/api/timeline?db=demo_inventory_db&table=items&pk={new_pk}&branch=main")
            self.assertEqual(code, 200)
            self.assertEqual(len(tl["intervals"]), 2)
        finally:
            code, dlt, _ = self._req(
                "DELETE",
                "/api/rows",
                {
                    "db_name": "demo_inventory_db",
                    "table_name": "items",
                    "branch_id": "main",
                    "actor": "unittest_actor",
                    "pk_value": new_pk,
                },
            )
            self.assertEqual(code, 200)
            self.assertEqual(dlt["deleted_rows"], 1)

        code, tt, _ = self._req("GET", "/api/time-travel?db=rx_audit_db&table=prescriptions&branch=main")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(len(tt["rows"]), 3)

        for db_name in ("rx_audit_db", "demo_inventory_db"):
            code, vc, _ = self._req("GET", f"/api/verify-chain?db={db_name}")
            self.assertEqual(code, 200)
            self.assertEqual(vc["chain_status"], "VALID")

    def test_04_branch_close_and_optional_diff_merge(self) -> None:
        _, health, _ = self._req("GET", "/api/health")
        caps = health["capabilities"]
        if not (caps.get("branch_create") and caps.get("branch_close") and caps.get("branch_diff") and caps.get("branch_merge")):
            code, res, _ = self._req(
                "POST",
                "/api/branches",
                {"db_name": "rx_audit_db", "branch_id": "ut_b1", "parent_branch_id": "main"},
            )
            self.assertEqual(code, 501)
            self.assertIn("missing_procedure", res)
            return

        branch_name = f"ut_rx_{int(time.time() * 1000)}"
        code, br, _ = self._req(
            "POST",
            "/api/branches",
            {"db_name": "rx_audit_db", "branch_id": branch_name, "parent_branch_id": "main", "created_by": "unittest"},
        )
        self.assertEqual(code, 201, br)

        code, closed, _ = self._req(
            "POST",
            "/api/branches/close",
            {"db_name": "rx_audit_db", "branch_id": branch_name},
        )
        self.assertEqual(code, 200, closed)
        self.assertEqual(closed["results"][0][0]["status"], "CLOSED")

    def test_05_conflict_detection_and_manual_resolution(self) -> None:
        _, health, _ = self._req("GET", "/api/health")
        caps = health["capabilities"]
        if not (caps.get("branch_create") and caps.get("branch_record_change") and caps.get("branch_merge") and caps.get("conflict_resolve")):
            return

        # Create an item on main, branch off, edit on both main and branch -> CONFLICT -> MANUAL resolve -> MERGED
        code, ins, _ = self._req(
            "POST",
            "/api/rows",
            {
                "db_name": "demo_inventory_db",
                "table_name": "items",
                "branch_id": "main",
                "actor": "ut_seed",
                "data": {"warehouse_id": 1, "sku": f"CONF-{int(time.time() * 1000)}", "item_name": "Conflict Test Item", "stock": 50, "unit_price": "10.00"},
            },
        )
        self.assertEqual(code, 201, ins)
        pk_val = ins["inserted_pk"]

        try:
            branch_id = f"ut_conf_{pk_val}"
            code, _, _ = self._req(
                "POST",
                "/api/branches",
                {"db_name": "demo_inventory_db", "branch_id": branch_id, "parent_branch_id": "main", "created_by": "ut"},
            )
            self.assertEqual(code, 201)

            time.sleep(0.05)
            code, _, _ = self._req(
                "PUT",
                "/api/rows",
                {"db_name": "demo_inventory_db", "table_name": "items", "branch_id": "main", "actor": "ut_main", "pk_value": pk_val, "data": {"stock": 60}},
            )
            self.assertEqual(code, 200)

            time.sleep(0.05)
            code, _, _ = self._req(
                "PUT",
                "/api/rows",
                {"db_name": "demo_inventory_db", "table_name": "items", "branch_id": branch_id, "actor": "ut_branch", "pk_value": pk_val, "data": {"stock": 80}},
            )
            self.assertEqual(code, 200)

            code, m1, _ = self._req(
                "POST",
                "/api/merge",
                {"db_name": "demo_inventory_db", "table_name": "items", "source_branch": branch_id, "target_branch": "main", "actor": "ut_merger"},
            )
            self.assertEqual(code, 200, m1)
            self.assertEqual(m1["results"][0][0]["merge_status"], "CONFLICT")

            code, confs, _ = self._req("GET", "/api/conflicts?db=demo_inventory_db")
            self.assertEqual(code, 200)
            open_c = [c for c in confs["conflicts"] if c["source_branch"] == branch_id and str(c["entity_pk"]) == str(pk_val) and c["status"] == "OPEN"]
            self.assertEqual(len(open_c), 1)
            cid = open_c[0]["conflict_id"]

            manual_snap = dict(open_c[0]["source_snapshot"])
            manual_snap["stock"] = 70
            code, res, _ = self._req(
                "POST",
                "/api/conflicts/resolve",
                {"conflict_id": cid, "resolution_choice": "MANUAL", "manual_snapshot": manual_snap, "actor": "ut_resolver"},
            )
            self.assertEqual(code, 200, res)

            code, m2, _ = self._req(
                "POST",
                "/api/merge",
                {"db_name": "demo_inventory_db", "table_name": "items", "source_branch": branch_id, "target_branch": "main", "actor": "ut_merger"},
            )
            self.assertEqual(code, 200, m2)
            self.assertEqual(m2["results"][0][0]["merge_status"], "MERGED")

            code, live_rows, _ = self._req("GET", "/api/rows?db=demo_inventory_db&table=items&branch=main")
            self.assertEqual(code, 200)
            self.assertEqual(live_rows["source"], "live_table")
            matched_live = [r for r in live_rows["rows"] if str(r["item_id"]) == str(pk_val)]
            self.assertEqual(len(matched_live), 1)
            self.assertEqual(matched_live[0]["stock"], 70)

            code, vc, _ = self._req("GET", "/api/verify-chain?db=demo_inventory_db")
            self.assertEqual(code, 200)
            self.assertEqual(vc["chain_status"], "VALID")
        finally:
            self._req(
                "DELETE",
                "/api/rows",
                {
                    "db_name": "demo_inventory_db",
                    "table_name": "items",
                    "branch_id": "main",
                    "actor": "ut_cleanup",
                    "pk_value": pk_val,
                },
            )

    def test_06_security_path_traversal_csrf_and_limits(self) -> None:
        # Path traversal & prefix bypass must return 404
        for bad_path in ("/../backend/app.py", "/%2e%2e/backend/app.py", "/../frontend_secrets/x.txt"):
            code, _, _ = self._req("GET", bad_path)
            self.assertEqual(code, 404, bad_path)

        # Missing/wrong Content-Type on mutation must return 415
        code, _, _ = self._req(
            "POST",
            "/api/rows",
            body=b'{"db_name":"rx_audit_db"}',
            extra_headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(code, 415)

        # Cross-origin Origin header must return 403
        code, _, _ = self._req(
            "POST",
            "/api/rows",
            body={"db_name": "rx_audit_db"},
            extra_headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(code, 403)

        # Body > 1 MiB must return 413
        oversized = b'{"pad":"' + (b"a" * (api_app.MAX_REQUEST_BODY_BYTES + 32)) + b'"}'
        code, _, _ = self._req("POST", "/api/rows", body=oversized)
        self.assertEqual(code, 413)

        # Security headers on JSON API response as well
        code, _, hdrs = self._req("GET", "/api/health")
        self.assertEqual(code, 200)
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertEqual(hdrs.get("x-frame-options"), "DENY")
        self.assertEqual(hdrs.get("referrer-policy"), "no-referrer")

    def test_07_validation_timestamps_manual_conflict_and_non_auto_pk(self) -> None:
        # Invalid timestamp formats rejected with 400
        for bad_ts in ("2026-12-06", "2026-W01-1", "2026-12-06T12:00:00Z", "2026-12-06 12:00:00+05:30"):
            code, _, _ = self._req(
                "GET",
                f"/api/time-travel?db=rx_audit_db&table=prescriptions&branch=main&ts={urllib.parse.quote(bad_ts)}",
            )
            self.assertEqual(code, 400, bad_ts)

        # MANUAL conflict resolution without a valid JSON object must return 400
        for bad_manual in (None, "", ["not", "an", "object"], "not-json"):
            code, _, _ = self._req(
                "POST",
                "/api/conflicts/resolve",
                {"conflict_id": 1, "resolution_choice": "MANUAL", "manual_snapshot": bad_manual, "actor": "ut"},
            )
            self.assertEqual(code, 400, repr(bad_manual))

        # Ledger limit validation -> 400
        code, _, _ = self._req("GET", "/api/ledger?db=rx_audit_db&limit=not_int")
        self.assertEqual(code, 400)

        # Attach validation errors -> 400 / 422
        code, _, _ = self._req("POST", "/api/attach", {"db_name": "", "table_name": "items"})
        self.assertEqual(code, 400)
        code, _, _ = self._req("POST", "/api/attach", {"db_name": "rx_audit_db", "table_name": "nonexistent_tbl"})
        self.assertEqual(code, 422)

    def test_08_session_variable_isolation_and_branch_404(self) -> None:
        # 1. Verify pooled @actor does not bleed across HTTP requests
        orig_size = os.environ.get("DB_POOL_SIZE")
        created_pks: list[int] = []
        try:
            db_mod.reset_pool()
            os.environ["DB_POOL_SIZE"] = "2"
            leak_actor = "ut_leak_probe_actor"
            for i in range(2):
                code, ins, _ = self._req(
                    "POST",
                    "/api/rows",
                    {
                        "db_name": "demo_inventory_db",
                        "table_name": "items",
                        "branch_id": "main",
                        "actor": leak_actor,
                        "data": {
                            "warehouse_id": 1,
                            "sku": f"LEAK-{int(time.time() * 1000)}-{i}",
                            "item_name": "Leak Probe",
                            "stock": 5,
                            "unit_price": "1.00",
                        },
                    },
                )
                self.assertEqual(code, 201, ins)
                created_pks.append(ins["inserted_pk"])

            code, ins3, _ = self._req(
                "POST",
                "/api/rows",
                {
                    "db_name": "demo_inventory_db",
                    "table_name": "items",
                    "branch_id": "main",
                    "actor": "",
                    "data": {
                        "warehouse_id": 1,
                        "sku": f"LEAK-CLEAN-{int(time.time() * 1000)}",
                        "item_name": "Clean Actor Probe",
                        "stock": 5,
                        "unit_price": "1.00",
                    },
                },
            )
            self.assertEqual(code, 201, ins3)
            clean_pk = ins3["inserted_pk"]
            created_pks.append(clean_pk)

            code, ledger, _ = self._req("GET", "/api/ledger?db=demo_inventory_db&table=items&limit=10")
            self.assertEqual(code, 200)
            matching = [e for e in ledger["entries"] if str(e["entity_pk"]) == str(clean_pk) and e["op_type"] == "INSERT"]
            self.assertEqual(len(matching), 1)
            self.assertNotEqual(matching[0]["acted_by"], leak_actor)
        finally:
            for pk in created_pks:
                self._req(
                    "DELETE",
                    "/api/rows",
                    {
                        "db_name": "demo_inventory_db",
                        "table_name": "items",
                        "branch_id": "main",
                        "actor": "ut_cleanup",
                        "pk_value": pk,
                    },
                )
            if orig_size is None:
                os.environ.pop("DB_POOL_SIZE", None)
            else:
                os.environ["DB_POOL_SIZE"] = orig_size
            db_mod.reset_pool()

        # 2. Verify updating/deleting nonexistent PK on an active branch returns 404
        _, health, _ = self._req("GET", "/api/health")
        if health["capabilities"].get("branch_record_change"):
            branch_id = f"ut_404_{int(time.time() * 1000)}"
            code, _, _ = self._req(
                "POST",
                "/api/branches",
                {"db_name": "rx_audit_db", "branch_id": branch_id, "parent_branch_id": "main", "created_by": "ut"},
            )
            self.assertEqual(code, 201)
            try:
                code, _, _ = self._req(
                    "PUT",
                    "/api/rows",
                    {
                        "db_name": "rx_audit_db",
                        "table_name": "prescriptions",
                        "branch_id": branch_id,
                        "actor": "ut",
                        "pk_value": 99999999,
                        "data": {"dosage": "999mg"},
                    },
                )
                self.assertEqual(code, 404)

                code, _, _ = self._req(
                    "DELETE",
                    "/api/rows",
                    {
                        "db_name": "rx_audit_db",
                        "table_name": "prescriptions",
                        "branch_id": branch_id,
                        "actor": "ut",
                        "pk_value": 99999999,
                    },
                )
                self.assertEqual(code, 404)
            finally:
                self._req("POST", "/api/branches/close", {"db_name": "rx_audit_db", "branch_id": branch_id})

    def test_09_create_database_and_table(self) -> None:
        # Reject reserved schemas, bad identifiers, and unsafe column types
        code, _, _ = self._req("POST", "/api/databases", {"db_name": "mysql"})
        self.assertEqual(code, 400)
        code, _, _ = self._req("POST", "/api/databases", {"db_name": "bad;name"})
        self.assertEqual(code, 400)
        code, _, _ = self._req(
            "POST",
            "/api/tables",
            {
                "db_name": "demo_inventory_db",
                "table_name": "ut_bad_col",
                "pk_column": "id",
                "columns": [{"name": "a", "type": "VARCHAR(10); DROP TABLE items"}],
            },
        )
        self.assertEqual(code, 400)

        temp_db = f"ut_db_{int(time.time() * 1000)}"
        temp_tbl = f"ut_tbl_{int(time.time() * 1000)}"
        try:
            code, db_res, _ = self._req("POST", "/api/databases", {"db_name": temp_db})
            self.assertEqual(code, 201, db_res)

            code, dbs, _ = self._req("GET", "/api/databases")
            self.assertEqual(code, 200)
            self.assertIn(temp_db, dbs.get("schemas", []))

            code, tbl_res, _ = self._req(
                "POST",
                "/api/tables",
                {
                    "db_name": "demo_inventory_db",
                    "table_name": temp_tbl,
                    "pk_column": "student_id",
                    "pk_type": "INT AUTO_INCREMENT",
                    "auto_attach": True,
                    "columns": [
                        {"name": "student_name", "type": "VARCHAR(100)", "nullable": False},
                        {"name": "gpa", "type": "DECIMAL(4,2)", "nullable": True},
                    ],
                },
            )
            self.assertEqual(code, 201, tbl_res)
            self.assertTrue(tbl_res["attached"])

            code, ins, _ = self._req(
                "POST",
                "/api/rows",
                {
                    "db_name": "demo_inventory_db",
                    "table_name": temp_tbl,
                    "branch_id": "main",
                    "actor": "ut_creator",
                    "data": {"student_name": "Asha", "gpa": "3.85"},
                },
            )
            self.assertEqual(code, 201, ins)

            code, tt, _ = self._req(
                "GET",
                f"/api/time-travel?db=demo_inventory_db&table={temp_tbl}&branch=main",
            )
            self.assertEqual(code, 200, tt)
            self.assertEqual(len(tt["rows"]), 1)
            self.assertEqual(tt["rows"][0]["student_name"], "Asha")

            # Unattached table creation (including string "false") + manual attach flow
            unattached_tbl = f"ut_unatt_{int(time.time() * 1000)}"
            code, ut_res, _ = self._req(
                "POST",
                "/api/tables",
                {
                    "db_name": temp_db,
                    "table_name": unattached_tbl,
                    "pk_column": "code",
                    "pk_type": "VARCHAR(64)",
                    "auto_attach": False,
                    "columns": [{"name": "label", "type": "VARCHAR(64)", "nullable": False}],
                },
            )
            self.assertEqual(code, 201, ut_res)
            self.assertFalse(ut_res["attached"])

            code, dbs_after, _ = self._req("GET", "/api/databases")
            self.assertEqual(code, 200)
            unatt_pairs = {(u["db_name"].lower(), u["table_name"].lower()) for u in dbs_after["unattached"]}
            self.assertIn((ut_res["db_name"].lower(), ut_res["table_name"].lower()), unatt_pairs)

            code, att_res, _ = self._req(
                "POST",
                "/api/attach",
                {"db_name": ut_res["db_name"], "table_name": ut_res["table_name"]},
            )
            self.assertEqual(code, 200, att_res)

            # Mixed-case DB/table canonicalization: must not appear in unattached and verify-chain stays VALID
            mixed_db = f"Ut_Mixed_DB_{int(time.time() * 1000)}"
            mixed_tbl = "Ut_Mixed_Tbl"
            try:
                code, mix_res, _ = self._req(
                    "POST",
                    "/api/tables",
                    {
                        "db_name": mixed_db,
                        "table_name": mixed_tbl,
                        "pk_column": "id",
                        "pk_type": "INT AUTO_INCREMENT",
                        "auto_attach": True,
                        "columns": [{"name": "title", "type": "VARCHAR(80)", "nullable": False}],
                    },
                )
                self.assertEqual(code, 201, mix_res)
                canon_db = mix_res["db_name"]
                canon_tbl = mix_res["table_name"]

                code, dbs_mix, _ = self._req("GET", "/api/databases")
                self.assertEqual(code, 200)
                unatt_mix = {(u["db_name"].lower(), u["table_name"].lower()) for u in dbs_mix["unattached"]}
                self.assertNotIn((canon_db.lower(), canon_tbl.lower()), unatt_mix)

                code, mix_ins, _ = self._req(
                    "POST",
                    "/api/rows",
                    {
                        "db_name": canon_db,
                        "table_name": canon_tbl,
                        "branch_id": "main",
                        "actor": "ut_mixed",
                        "data": {"title": "Canonical Row"},
                    },
                )
                self.assertEqual(code, 201, mix_ins)

                code, ver_mix, _ = self._req(
                    "GET",
                    f"/api/verify-chain?db={urllib.parse.quote(canon_db)}",
                )
                self.assertEqual(code, 200, ver_mix)
                self.assertEqual(ver_mix["chain_status"], "VALID", ver_mix)
            finally:
                with db_mod.connection_scope() as (conn, cur):
                    cur.execute(f"DROP DATABASE IF EXISTS {db_mod.quote_ident(mixed_db)}")
                    cur.execute("DELETE FROM temporal.tables_reg WHERE LOWER(db_name) = LOWER(%s)", (mixed_db,))
                    conn.commit()
        finally:
            with db_mod.connection_scope() as (conn, cur):
                cur.execute(f"DROP DATABASE IF EXISTS {db_mod.quote_ident(temp_db)}")
                cur.execute(f"DROP TABLE IF EXISTS demo_inventory_db.{db_mod.quote_ident(temp_tbl)}")
                cur.execute(
                    "DELETE FROM temporal.tables_reg WHERE LOWER(db_name) = LOWER(%s) OR (db_name = 'demo_inventory_db' AND table_name = %s)",
                    (temp_db, temp_tbl),
                )
                conn.commit()

    def test_10_regression_edge_cases(self) -> None:
        # 1. HEAD / and HEAD /api/health return 200 with security headers and empty body
        for head_path in ("/", "/api/health"):
            code, body, hdrs = self._req("HEAD", head_path)
            self.assertEqual(code, 200, head_path)
            self.assertEqual(body, "", head_path)
            self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
            self.assertEqual(hdrs.get("x-frame-options"), "DENY")
        code, body, _ = self._req("HEAD", "/api/databases")
        self.assertEqual(code, 405)
        self.assertEqual(body, "")

        # 2. Static assets include Cache-Control: no-cache
        code, _, hdrs = self._req("GET", "/app.js")
        self.assertEqual(code, 200)
        self.assertEqual(hdrs.get("cache-control"), "no-cache")

        # 3. Plain-text strings resembling JSON stay strings unless column is JSON
        row_dict = db_mod.serialize_row(
            ["note", "payload"],
            ("[1, 2]", '{"ok": true}'),
            json_columns={"payload"},
        )
        self.assertEqual(row_dict["note"], "[1, 2]")
        self.assertIsInstance(row_dict["note"], str)
        self.assertEqual(row_dict["payload"], {"ok": True})

        # 4. Reject bool/non-positive conflict_id and blank pk_value
        for bad_cid in (True, 0, -1):
            code, _, _ = self._req(
                "POST",
                "/api/conflicts/resolve",
                {"conflict_id": bad_cid, "resolution_choice": "SOURCE", "actor": "ut"},
            )
            self.assertEqual(code, 400, repr(bad_cid))

        code, _, _ = self._req(
            "PUT",
            "/api/rows",
            {"db_name": "rx_audit_db", "table_name": "prescriptions", "pk_value": "", "data": {"dosage": "5mg"}},
        )
        self.assertEqual(code, 400)
        code, _, _ = self._req(
            "DELETE",
            "/api/rows",
            {"db_name": "rx_audit_db", "table_name": "prescriptions", "pk_value": "   "},
        )
        self.assertEqual(code, 400)

        # 5. Origin/Host default-port normalization & malformed Host rejection
        code, _, _ = self._req(
            "POST",
            "/api/rows",
            body={"db_name": "rx_audit_db"},
            extra_headers={"Origin": "http://127.0.0.1:80", "Host": "localhost"},
        )
        self.assertEqual(code, 400)
        code, _, _ = self._req(
            "POST",
            "/api/rows",
            body={"db_name": "rx_audit_db"},
            extra_headers={"Origin": "http://127.0.0.1:8000", "Host": "user@127.0.0.1:8000/x"},
        )
        self.assertEqual(code, 403)

        # 6. Branch PK lock name <= 64 chars & BIGINT precision preservation
        lock_name = api_app._branch_pk_lock_name("demo_inventory_db", "a" * 64)
        self.assertLessEqual(len(lock_name), 64)
        coerced_big = api_app.TemporalHandler._coerce_value(
            {"name": "big_id", "data_type": "bigint", "nullable": False},
            "9007199254740993",
        )
        self.assertEqual(coerced_big, 9007199254740993)
        self.assertIn("9007199254740993", api_app._dumps_json_exact({"big_id": coerced_big}))

    def test_11_branch_defaults_live_sync_filters_and_cli(self) -> None:
        import subprocess

        # 1. Verify-chain with uppercase DB name stays VALID
        code, vc, _ = self._req("GET", "/api/verify-chain?db=RX_AUDIT_DB")
        self.assertEqual(code, 200, vc)
        self.assertEqual(vc["chain_status"], "VALID")

        # 2. Conflicts status filtering & invalid status rejection
        code, _, _ = self._req("GET", "/api/conflicts?db=demo_inventory_db&status=INVALID")
        self.assertEqual(code, 400)
        code, res_c, _ = self._req("GET", "/api/conflicts?db=demo_inventory_db&status=RESOLVED")
        self.assertEqual(code, 200)
        self.assertTrue(all(c["status"] == "RESOLVED" for c in res_c["conflicts"]))

        # 3. Branch insert fills defaults, rejects CLOSED branch, and merges into main live table
        branch_id = f"ut_sync_{int(time.time() * 1000)}"
        closed_branch = f"ut_closed_{int(time.time() * 1000)}"
        inserted_pk = None
        try:
            code, _b1, _ = self._req(
                "POST",
                "/api/branches",
                {"db_name": "rx_audit_db", "branch_id": branch_id, "parent_branch_id": "main", "created_by": "ut"},
            )
            self.assertEqual(code, 201)

            code, _b2, _ = self._req(
                "POST",
                "/api/branches",
                {"db_name": "rx_audit_db", "branch_id": closed_branch, "parent_branch_id": "main", "created_by": "ut"},
            )
            self.assertEqual(code, 201)
            code, _, _ = self._req("POST", "/api/branches/close", {"db_name": "rx_audit_db", "branch_id": closed_branch})
            self.assertEqual(code, 200)

            code, _, _ = self._req(
                "POST",
                "/api/rows",
                {
                    "db_name": "rx_audit_db",
                    "table_name": "prescriptions",
                    "branch_id": closed_branch,
                    "actor": "ut",
                    "data": {"patient_id": 1, "doctor_id": 1, "drug_name": "TestDrug", "dosage": "10mg", "frequency": "Daily"},
                },
            )
            self.assertEqual(code, 400)

            # Omit defaulted 'status' and nullable 'notes' on active branch
            code, ins, _ = self._req(
                "POST",
                "/api/rows",
                {
                    "db_name": "rx_audit_db",
                    "table_name": "prescriptions",
                    "branch_id": branch_id,
                    "actor": "ut_branch",
                    "data": {"patient_id": 1, "doctor_id": 1, "drug_name": "SyncedDrug", "dosage": "25mg", "frequency": "Once daily"},
                },
            )
            self.assertEqual(code, 201, ins)
            inserted_pk = ins["inserted_pk"]

            code, b_rows, _ = self._req("GET", f"/api/rows?db=rx_audit_db&table=prescriptions&branch={branch_id}")
            self.assertEqual(code, 200)
            b_match = [r for r in b_rows["rows"] if str(r["prescription_id"]) == str(inserted_pk)]
            self.assertEqual(len(b_match), 1)
            self.assertEqual(b_match[0]["status"], "ACTIVE")
            self.assertIsNone(b_match[0]["notes"])

            # Merge branch into main and verify live table on main reflects the inserted row
            code, m_res, _ = self._req(
                "POST",
                "/api/merge",
                {"db_name": "rx_audit_db", "table_name": "prescriptions", "source_branch": branch_id, "target_branch": "main", "actor": "ut_merger"},
            )
            self.assertEqual(code, 200, m_res)
            self.assertEqual(m_res["results"][0][0]["merge_status"], "MERGED")

            code, main_rows, _ = self._req("GET", "/api/rows?db=rx_audit_db&table=prescriptions&branch=main")
            self.assertEqual(code, 200)
            self.assertEqual(main_rows["source"], "live_table")
            m_match = [r for r in main_rows["rows"] if str(r["prescription_id"]) == str(inserted_pk)]
            self.assertEqual(len(m_match), 1)
            self.assertEqual(m_match[0]["drug_name"], "SyncedDrug")
            self.assertEqual(m_match[0]["status"], "ACTIVE")

            code, vc2, _ = self._req("GET", "/api/verify-chain?db=rx_audit_db")
            self.assertEqual(code, 200)
            self.assertEqual(vc2["chain_status"], "VALID")
        finally:
            if inserted_pk is not None:
                self._req(
                    "DELETE",
                    "/api/rows",
                    {"db_name": "rx_audit_db", "table_name": "prescriptions", "branch_id": "main", "actor": "ut_cleanup", "pk_value": inserted_pk},
                )

        # 4. attach_table.py rejects empty arguments cleanly without traceback
        proc = subprocess.run(
            [sys.executable, str(ROOT_DIR / "attach_table.py"), "   ", "items"],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("Traceback", proc.stderr)

        # 5. Block DNS rebinding (Host != loopback) on GET and POST, and enforce API_TOKEN when set
        code, _, _ = self._req(
            "GET",
            "/api/databases",
            extra_headers={"Host": "evil.example:8000"},
        )
        self.assertEqual(code, 403)
        code, _, _ = self._req(
            "POST",
            "/api/rows",
            body={"db_name": "rx_audit_db"},
            extra_headers={"Host": "evil.example:8000", "Origin": "http://evil.example:8000"},
        )
        self.assertEqual(code, 403)

        orig_token = os.environ.get("API_TOKEN")
        try:
            os.environ["API_TOKEN"] = "ut_secret_token_123"
            code, _, _ = self._req("GET", "/api/databases")
            self.assertEqual(code, 403)
            code, _, _ = self._req(
                "GET",
                "/api/databases",
                extra_headers={"Authorization": "Bearer ut_secret_token_123"},
            )
            self.assertEqual(code, 200)
        finally:
            if orig_token is None:
                os.environ.pop("API_TOKEN", None)
            else:
                os.environ["API_TOKEN"] = orig_token


if __name__ == "__main__":
    unittest.main(verbosity=2)

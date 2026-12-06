#!/usr/bin/env python3
"""Automated API and SQL QA verification suite for Gowtham's deliverables."""

from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.error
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

    def _req(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict | str]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8")
                ctype = resp.headers.get("Content-Type", "")
                return resp.status, (json.loads(raw) if "application/json" in ctype else raw)
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8")
            return err.code, json.loads(raw)

    def test_01_static_assets_and_health(self) -> None:
        for asset in ("/", "/styles.css", "/app.js"):
            code, body = self._req("GET", asset)
            self.assertEqual(code, 200)
            self.assertGreater(len(body), 100)

        code, health = self._req("GET", "/api/health")
        self.assertEqual(code, 200)
        self.assertTrue(health["capabilities"]["core_temporal_engine"])

    def test_02_databases_schema_and_seeded_rows(self) -> None:
        code, dbs = self._req("GET", "/api/databases")
        self.assertEqual(code, 200)
        names = {(r["db_name"], r["table_name"]) for r in dbs["registered"]}
        self.assertIn(("rx_audit_db", "prescriptions"), names)
        self.assertIn(("demo_inventory_db", "items"), names)

        code, schema = self._req("GET", "/api/schema?db=rx_audit_db&table=prescriptions")
        self.assertEqual(code, 200)
        self.assertEqual(schema["pk_column"], "prescription_id")

        code, rows = self._req("GET", "/api/rows?db=rx_audit_db&table=prescriptions&branch=main")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(len(rows["rows"]), 3)

    def test_03_crud_timeline_time_travel_and_verify_chain(self) -> None:
        code, ins = self._req(
            "POST",
            "/api/rows",
            {
                "db_name": "demo_inventory_db",
                "table_name": "items",
                "branch_id": "main",
                "actor": "unittest_actor",
                "data": {
                    "warehouse_id": 1,
                    "sku": "UT-ITEM-01",
                    "item_name": "UnitTest Syringe",
                    "stock": 40,
                    "unit_price": "3.25",
                },
            },
        )
        self.assertEqual(code, 201)
        new_pk = ins["inserted_pk"]

        code, upd = self._req(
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

        code, tl = self._req("GET", f"/api/timeline?db=demo_inventory_db&table=items&pk={new_pk}&branch=main")
        self.assertEqual(code, 200)
        self.assertEqual(len(tl["intervals"]), 2)

        code, dlt = self._req(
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

        code, tt = self._req("GET", "/api/time-travel?db=rx_audit_db&table=prescriptions&branch=main")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(len(tt["rows"]), 3)

        for db_name in ("rx_audit_db", "demo_inventory_db"):
            code, vc = self._req("GET", f"/api/verify-chain?db={db_name}")
            self.assertEqual(code, 200)
            self.assertEqual(vc["chain_status"], "VALID")

    def test_04_branch_close_and_optional_diff_merge(self) -> None:
        _, health = self._req("GET", "/api/health")
        caps = health["capabilities"]
        if not (caps.get("branch_create") and caps.get("branch_close") and caps.get("branch_diff") and caps.get("branch_merge")):
            code, res = self._req(
                "POST",
                "/api/branches",
                {"db_name": "rx_audit_db", "branch_id": "ut_b1", "parent_branch_id": "main"},
            )
            self.assertEqual(code, 501)
            self.assertIn("missing_procedure", res)
            return

        branch_name = "ut_rx_branch"
        # Ensure branch is created cleanly
        code, br = self._req(
            "POST",
            "/api/branches",
            {"db_name": "rx_audit_db", "branch_id": branch_name, "parent_branch_id": "main", "created_by": "unittest"},
        )
        if code == 422:
            # Already exists from an earlier run; create unique one
            import time
            branch_name = f"ut_rx_{int(time.time())}"
            code, br = self._req(
                "POST",
                "/api/branches",
                {"db_name": "rx_audit_db", "branch_id": branch_name, "parent_branch_id": "main", "created_by": "unittest"},
            )
        self.assertEqual(code, 201, br)

        code, closed = self._req(
            "POST",
            "/api/branches/close",
            {"db_name": "rx_audit_db", "branch_id": branch_name},
        )
        self.assertEqual(code, 200, closed)
        self.assertEqual(closed["results"][0][0]["status"], "CLOSED")

    def test_05_conflict_detection_and_manual_resolution(self) -> None:
        _, health = self._req("GET", "/api/health")
        caps = health["capabilities"]
        if not (caps.get("branch_create") and caps.get("branch_record_change") and caps.get("branch_merge") and caps.get("conflict_resolve")):
            return

        import time
        # Create an item on main, branch off, edit on both main and branch -> CONFLICT -> MANUAL resolve -> MERGED
        code, ins = self._req(
            "POST",
            "/api/rows",
            {
                "db_name": "demo_inventory_db",
                "table_name": "items",
                "branch_id": "main",
                "actor": "ut_seed",
                "data": {"warehouse_id": 1, "sku": f"CONF-{int(time.time())}", "item_name": "Conflict Test Item", "stock": 50, "unit_price": "10.00"},
            },
        )
        self.assertEqual(code, 201, ins)
        pk_val = ins["inserted_pk"]

        branch_id = f"ut_conf_{pk_val}"
        code, _ = self._req(
            "POST",
            "/api/branches",
            {"db_name": "demo_inventory_db", "branch_id": branch_id, "parent_branch_id": "main", "created_by": "ut"},
        )
        self.assertEqual(code, 201)

        time.sleep(0.05)
        code, _ = self._req(
            "PUT",
            "/api/rows",
            {"db_name": "demo_inventory_db", "table_name": "items", "branch_id": "main", "actor": "ut_main", "pk_value": pk_val, "data": {"stock": 60}},
        )
        self.assertEqual(code, 200)

        time.sleep(0.05)
        code, _ = self._req(
            "PUT",
            "/api/rows",
            {"db_name": "demo_inventory_db", "table_name": "items", "branch_id": branch_id, "actor": "ut_branch", "pk_value": pk_val, "data": {"stock": 80}},
        )
        self.assertEqual(code, 200)

        code, m1 = self._req(
            "POST",
            "/api/merge",
            {"db_name": "demo_inventory_db", "table_name": "items", "source_branch": branch_id, "target_branch": "main", "actor": "ut_merger"},
        )
        self.assertEqual(code, 200, m1)
        self.assertEqual(m1["results"][0][0]["merge_status"], "CONFLICT")

        code, confs = self._req("GET", "/api/conflicts?db=demo_inventory_db")
        self.assertEqual(code, 200)
        open_c = [c for c in confs["conflicts"] if c["source_branch"] == branch_id and str(c["entity_pk"]) == str(pk_val) and c["status"] == "OPEN"]
        self.assertEqual(len(open_c), 1)
        cid = open_c[0]["conflict_id"]

        manual_snap = dict(open_c[0]["source_snapshot"])
        manual_snap["stock"] = 70
        code, res = self._req(
            "POST",
            "/api/conflicts/resolve",
            {"conflict_id": cid, "resolution_choice": "MANUAL", "manual_snapshot": manual_snap, "actor": "ut_resolver"},
        )
        self.assertEqual(code, 200, res)

        code, m2 = self._req(
            "POST",
            "/api/merge",
            {"db_name": "demo_inventory_db", "table_name": "items", "source_branch": branch_id, "target_branch": "main", "actor": "ut_merger"},
        )
        self.assertEqual(code, 200, m2)
        self.assertEqual(m2["results"][0][0]["merge_status"], "MERGED")

        code, vc = self._req("GET", "/api/verify-chain?db=demo_inventory_db")
        self.assertEqual(code, 200)
        self.assertEqual(vc["chain_status"], "VALID")


if __name__ == "__main__":
    unittest.main(verbosity=2)

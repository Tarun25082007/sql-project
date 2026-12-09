# Temporal Engine — Universal Audit, Time-Travel & Git-Style Branching for MySQL 8.0+

## 1. Vision & Problem Statement
Vanilla MySQL 8.0+ does not natively support SQL:2011 system-versioned temporal tables, tamper-evident cryptographic audit chains, or Git-style data branching and merging. Most teams solve this by cramming history logic into application ORMs, which can be bypassed by direct SQL queries and must be rebuilt from scratch for every new database.

**The Vision:** Build a standalone, plug-and-play relational engine (`temporal_engine`) natively inside **MySQL 8.0+** that attaches to **any existing or future database** on the server—giving clean, unmodified user tables immutable history, microsecond time-travel queries, cryptographic tamper detection, and parallel branching with 3-way merge conflict resolution.

## 2. Primary Showcase Domain & Reusability Proof
* **Primary Domain (`rx_audit_db`):** A Medical / Regulatory Compliance Prescription Audit System (`patients`, `doctors`, `prescriptions`) where overwriting or physically deleting historical prescription records is strictly forbidden.
* **Reusability Proof (`demo_inventory_db`):** A completely unrelated database attached with a single CLI command to prove the engine requires zero schema changes on target databases.

## 3. Core Capabilities
* **Plug-and-Play Attachment (`INFORMATION_SCHEMA` Codegen):** Target tables stay completely clean—no `branch_id`, `valid_from`, or audit columns added. The only requirement is a single-column primary key. Running `python attach_table.py <db_name> <table_name>` queries `temporal_engine.sp_generate_attach_sql` and automatically installs `AFTER INSERT`, `AFTER UPDATE`, and `AFTER DELETE` JSON-snapshot triggers.
* **Immutable Append-Only Ledger & Cryptographic Hash Chain:** Every write across any attached database is captured in `temporal_engine.audit_ledger` as a JSON snapshot. `BEFORE UPDATE` and `BEFORE DELETE` triggers raise `SIGNAL SQLSTATE '45000'` to physically block tampering. Each database maintains its own independent SHA-256 hash chain (`prev_row_hash` -> `row_hash`), verified row-by-row via a cursor-based procedure (`sp_verify_audit_chain`).
* **Point-in-Time ("Time-Travel") Queries:** Reconstruct the exact state of any attached table on any branch at any past microsecond (`DATETIME(6)`) using a Recursive CTE (`branch_lineage`) + `ROW_NUMBER()` without duplicating data or mutating live state. Half-open validity intervals `[valid_from, valid_to)` are exposed dynamically through the `v_audit_timeline` view using MySQL 8.0 `LEAD()`.
* **Git-Style Branching, Diffs & 3-Way Merges:** Create lightweight parallel branches (e.g., `draft_revision` off `main`) storing only JSON deltas. Compare branches side-by-side via stored procedures and merge changes inside `START TRANSACTION` with `SELECT ... FOR UPDATE`. True 3-way conflict detection flags rows modified in both source and target after `base_timestamp`, stages them in `merge_conflicts`, and rolls back cleanly until explicitly resolved.

## 4. Database-First Architecture & MySQL 8.0 Design Decisions
* **80%+ Database Layer Logic:** Triggers, stored procedures, Recursive CTEs, window functions, cursors, and ACID transactions live inside `temporal_engine`.
* **Thin, ORM-Free Application Layer:** The backend executes raw parameterized `CALL temporal_engine.sp_...()` statements only. The UI prioritizes functional verification (Database/Table Selector, Live/Branch Editor, Time-Travel Picker, Branch Diff & Merge, Audit Hash Verifier) over visual polish.
* **Engineered Around Hard MySQL 8.0 Constraints:**
  * *Error 1442 (Mutating Table Restriction):* Avoided by keeping `audit_ledger` strictly append-only and never modifying a table inside its own trigger.
  * *Error 1295 (`CREATE TRIGGER` forbidden in prepared statements):* Solved cleanly via `sp_generate_attach_sql` (SQL metadata generation) + `attach_table.py` (DDL execution wrapper).
  * *`AUTO_INCREMENT` Timing:* `NEW.ledger_id` is excluded from `BEFORE INSERT` SHA-256 hashing because auto-increment IDs are `0` prior to insert.

## 5. Repository Structure & Team Ownership
To avoid merge conflicts, contributors and AI agents must stay strictly within assigned file boundaries:

| Member | Role | Owned Files |
| :--- | :--- | :--- |
| **Tarun** | Temporal & Immutability Engine | `.gitignore`, `01_engine_schema.sql`, `02_engine_triggers_hash.sql`, `03_engine_time_travel_attach.sql`, `attach_table.py` |
| **Farhan** | Branching, Diff & 3-Way Merge Engine | `04_branch_sps.sql`, `05_diff_merge_sps.sql` |
| **Gowtham** | Seed Data, Thin API, Functional UI & QA | `06_seed.sql`, `test_suite.sql`, `backend/`, `frontend/` |

## 6. Strict Guardrails for AI Agents & Contributors
1. **Strict MySQL 8.0+ (InnoDB) Dialect Only:** Never use PostgreSQL or MariaDB syntax (no `FULL OUTER JOIN`, no `RETURNING`, no dynamic SQL inside triggers).
2. **Zero Business Logic in Backend/Frontend:** Never introduce an ORM. Never compute diffs, merge conflicts, time-travel filtering, or SHA-256 hashes in JS/Python—every operation must execute inside `temporal_engine` stored procedures.
3. **Zero Schema Pollution on Target DBs:** Never add `branch_id`, `valid_from`, `valid_to`, or soft-delete columns to `rx_audit_db` or any other target database.
4. **Hash Formula Parity:** The `SHA2(CONCAT_WS('|', ...), 256)` payload order and `DATETIME(6)` formatting in `trg_ledger_before_insert` and `sp_verify_audit_chain` must remain identical character-for-character.
5. **Respect File Ownership:** Do not edit another teammate's SQL or application files without explicit instruction.

## 7. Quick Start & Setup

### Prerequisites
* **MySQL 8.0+** running locally (or reachable over TCP).
* **Python 3.10+** with `mysql-connector-python>=8.0.0`.

### 1. Configure Environment & Install Dependencies
```bash
cp .env.example .env
# Edit .env with your MySQL credentials (DB_HOST, DB_PORT, DB_USER, DB_PASSWORD)
# Optional runtime settings:
#   API_HOST=127.0.0.1   API_PORT=8000
#   DB_POOL_SIZE=16      (clamped 2..32)
#   API_DEBUG=0          (set to 1 to expose raw 500 exception strings in API JSON)
pip install -r backend/requirements.txt
```

### 2. Initialize Databases, Seed Data & Run SQL QA
Ensure all SQL scripts (`01_engine_schema.sql` through `06_seed.sql`, plus `test_suite.sql` for `--with-qa`) are present in the repository root before running setup.
```bash
python backend/setup_db.py --fresh --with-qa
```
This verifies MySQL 8.0+ and required scripts (`01`–`03`, plus `test_suite.sql` when `--with-qa` is passed) before dropping databases, rebuilds `temporal_engine`, `rx_audit_db`, `demo_inventory_db`, and `qa_temporal_db`, executes `01_engine_schema.sql` through `06_seed.sql` in order, and runs `test_suite.sql` (exiting non-zero if any QA assertion fails).

### 3. Start the API & Web Console
```bash
python backend/app.py
```
Open `http://127.0.0.1:8000` in your browser (override bind address with `API_HOST` / `API_PORT` in `.env`).

> **Localhost Security:** Mutating endpoints (`POST`/`PUT`/`DELETE`) enforce `Content-Type: application/json` (`415` otherwise) and reject cross-origin `Origin` headers (`403`), while static and API responses include `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and a strict self-only `Content-Security-Policy` on HTML.

### 4. Attach Triggers to Any New Table (Zero Schema Changes)
```bash
python attach_table.py <db_name> <table_name>
```

## 8. Web Console Modules
1. **Live / Branch Editor:** Browse and edit rows on `main` (live MySQL table) or isolated branches, view valid-time record history (`sp_record_timeline`), and attach new tables (`sp_generate_attach_sql`).
2. **Time-Travel:** Query any attached table on any branch at any past microsecond (`sp_time_travel`) with one-click recent audit timestamp chips.
3. **Branches & Merge:** Create and close branches (`sp_create_branch`, `sp_close_branch`), run 3-way diffs (`sp_diff_branches`), execute transactional merges (`sp_merge_branch`), and resolve staged conflicts (`SOURCE`, `TARGET`, or `MANUAL` JSON via `sp_resolve_conflict`).
4. **Audit Verifier:** Inspect the append-only `audit_ledger` and run row-by-row SHA-256 chain verification (`sp_verify_audit_chain`).

## 9. Verification & Tests
* **API Integration & Security Suite (8 tests):**
  ```bash
  python backend/test_api.py
  ```
* **Core Engine Stress & Tamper Suite (scripts `01`–`03`):**
  ```bash
  python verify_engine.py
  ```
  > Note: `verify_engine.py` rebuilds `temporal_engine`, `rx_audit_db`, and `demo_inventory_db` from scripts `01`–`03`. Re-run `python backend/setup_db.py --fresh --with-qa` afterward to restore scripts `04`–`06` and seeded data.

* **Follow-up Checklist (Tarun-owned CLI/verification scripts — not modified here per §5):**
  * `attach_table.py`: reject empty CLI arguments (`db_name`/`table_name`) and reuse `backend/db.py:load_dotenv`.
  * `verify_engine.py`: verify `01`–`03` SQL files exist before `DROP DATABASE IF EXISTS temporal_engine`, and reuse `backend/db.py` (`load_dotenv`, `execute_sql_script`).

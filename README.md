# Temporal Engine — Universal Audit, Time-Travel & Git-Style Branching for MySQL 8.0+

## 1. Vision & Problem Statement
Vanilla MySQL 8.0+ does not natively support SQL:2011 system-versioned temporal tables, tamper-evident cryptographic audit chains, or Git-style data branching and merging. Most teams solve this by cramming history logic into application ORMs, which can be bypassed by direct SQL queries and must be rebuilt from scratch for every new database.

**The Vision:** Build a standalone, plug-and-play relational engine (`temporal`) natively inside **MySQL 8.0+** that attaches to **any existing or future database** on the server—giving clean, unmodified user tables immutable history, microsecond time-travel queries, cryptographic tamper detection, and parallel branching with 3-way merge conflict resolution.

## 2. Primary Showcase Domain & Reusability Proof
* **Primary Domain (`rx_audit_db`):** A Medical / Regulatory Compliance Prescription Audit System (`patients`, `doctors`, `prescriptions`) where overwriting or physically deleting historical prescription records is strictly forbidden.
* **Reusability Proof (`demo_inventory_db`):** A completely unrelated database attached with a single CLI command to prove the engine requires zero schema changes on target databases.

## 3. Core Capabilities
* **Plug-and-Play Attachment (`INFORMATION_SCHEMA` Codegen):** Target tables stay completely clean—no `branch_id`, `valid_from`, or audit columns added. The only requirement is a single-column primary key. Running `python attach_table.py <db_name> <table_name>` queries `temporal.sp_attach` and automatically installs `AFTER INSERT`, `AFTER UPDATE`, and `AFTER DELETE` JSON-snapshot triggers.
* **Immutable Append-Only Ledger & Cryptographic Hash Chain:** Every write across any attached database is captured in `temporal.ledger` as a JSON snapshot. `BEFORE UPDATE` and `BEFORE DELETE` triggers raise `SIGNAL SQLSTATE '45000'` to physically block tampering. Each database maintains its own independent SHA-256 hash chain (`prev_row_hash` -> `row_hash`), verified row-by-row via a cursor-based procedure (`sp_verify`).
* **Point-in-Time ("Time-Travel") Queries:** Reconstruct the exact state of any attached table on any branch at any past microsecond (`DATETIME(6)`) using `sp_as_of`, which leverages a Recursive CTE (`branch_lineage`) + `ROW_NUMBER()` and `JSON_TABLE` to return real typed table columns alongside `_branch`, `_op`, `_actor`, and `_valid_from` metadata—without duplicating data or mutating live state. Half-open validity intervals `[valid_from, valid_to)` are exposed dynamically through the `v_timeline` view using MySQL 8.0 `LEAD()`.
* **Git-Style Branching, Diffs & 3-Way Merges:** Create lightweight parallel branches (e.g., `draft_revision` off `main`) storing only JSON deltas via `sp_branch_write`, or mutate isolated branches directly with plain-SQL procedures (`sp_branch_insert`, `sp_branch_update`, `sp_branch_delete`) with zero JSON required. Compare branches side-by-side via stored procedures (`sp_diff`) and merge changes inside `START TRANSACTION` with `SELECT ... FOR UPDATE`. True 3-way conflict detection flags rows modified in both source and target after `base_timestamp`, stages them in `conflicts`, and rolls back cleanly until explicitly resolved via `sp_resolve`.

## 4. Database-First Architecture & MySQL 8.0 Design Decisions
* **80%+ Database Layer Logic:** Triggers, stored procedures, Recursive CTEs, window functions, cursors, and ACID transactions live inside `temporal`.
* **Thin, ORM-Free Application Layer:** The backend executes raw parameterized `CALL temporal.sp_...()` statements only, with `POST /api/databases` (`temporal.sp_init_db`) and `POST /api/tables` (`CREATE TABLE` + optional `sp_attach`) for creating tracked schemas and tables. The UI prioritizes functional verification (Database/Table Selector, `+ New DB / Table` & `Attach Table` modals, Live/Branch Editor, Time-Travel Picker, Branch Diff & Merge, Audit Hash Verifier) over visual polish.
* **Engineered Around Hard MySQL 8.0 Constraints:**
  * *Error 1442 (Mutating Table Restriction):* Avoided by keeping `ledger` strictly append-only and never modifying a table inside its own trigger.
  * *Error 1295 (`CREATE TRIGGER` forbidden in prepared statements):* Solved cleanly via `sp_attach` (SQL metadata generation) + `attach_table.py` (DDL execution wrapper).
  * *`AUTO_INCREMENT` Timing:* `NEW.ledger_id` is excluded from `BEFORE INSERT` SHA-256 hashing because auto-increment IDs are `0` prior to insert.

## 5. Repository Structure & Team Ownership
To avoid merge conflicts, contributors and AI agents must stay strictly within assigned file boundaries:

| Member | Role | Owned Files |
| :--- | :--- | :--- |
| **Tarun** | Temporal & Immutability Engine | `.gitignore`, `01_schema.sql`, `02_triggers.sql`, `03_time_travel.sql`, `attach_table.py` |
| **Farhan** | Branching, Diff & 3-Way Merge Engine | `04_branches.sql`, `05_merge.sql` |
| **Gowtham** | Seed Data, Thin API, Functional UI & QA | `06_seed.sql`, `test_suite.sql`, `backend/`, `frontend/` |

## 6. Strict Guardrails for AI Agents & Contributors
1. **Strict MySQL 8.0+ (InnoDB) Dialect Only:** Never use PostgreSQL or MariaDB syntax (no `FULL OUTER JOIN`, no `RETURNING`, no dynamic SQL inside triggers).
2. **Zero Business Logic in Backend/Frontend:** Never introduce an ORM. Never compute diffs, merge conflicts, time-travel filtering, or SHA-256 hashes in JS/Python—every operation must execute inside `temporal` stored procedures.
3. **Zero Schema Pollution on Target DBs:** Never add `branch_id`, `valid_from`, `valid_to`, or soft-delete columns to `rx_audit_db` or any other target database.
4. **Hash Formula Parity:** The `SHA2(CONCAT_WS('|', ...), 256)` payload order and `DATETIME(6)` formatting in `trg_ledger_bi` and `sp_verify` must remain identical character-for-character.
5. **Respect File Ownership:** Do not edit another teammate's SQL or application files without explicit instruction.

## 7. Quick Start & Setup

### Prerequisites
* **MySQL 8.0+** running locally (or reachable over TCP).
* **Python 3.10+** with `mysql-connector-python>=8.0.0`.

### Option A: 1-Click Windows Launcher
```bat
start-dev.bat
```
`start-dev.bat` verifies Python 3.10+ on `PATH`, creates `.env` from `.env.example` if missing, installs `backend/requirements.txt` if `mysql.connector` is missing, runs `python backend\setup_db.py --clean-start`, waits for `API_HOST`/`API_PORT` (default `127.0.0.1:8000`) to bind and opens the browser, then starts `python backend\app.py`.

### Option B: Manual Setup

#### 1. Configure Environment & Install Dependencies
```bash
cp .env.example .env
# Edit .env with your MySQL credentials (DB_HOST, DB_PORT, DB_USER, DB_PASSWORD)
# Optional runtime settings:
#   API_HOST=127.0.0.1   API_PORT=8000
#   DB_POOL_SIZE=16      (clamped 2..32)
#   API_DEBUG=0          (set to 1 to expose raw 500 exception strings in API JSON)
pip install -r backend/requirements.txt
```

#### 2. Initialize Databases, Seed Data & Run SQL QA
Ensure all SQL scripts (`01_schema.sql` through `06_seed.sql`, plus `test_suite.sql` for `--with-qa`) are merged from teammate branches into the repository root before running setup or integration tests.
```bash
python backend/setup_db.py --fresh --with-qa
```
This verifies MySQL 8.0+ and required scripts (`01`–`03`, plus `test_suite.sql` when `--with-qa` is passed) before dropping databases, rebuilds `temporal`, `rx_audit_db`, `demo_inventory_db`, and `qa_temporal_db`, executes `01_schema.sql` through `06_seed.sql` in order, and runs `test_suite.sql` (exiting non-zero if any QA assertion fails).

Use `--clean-start` (used by `start-dev.bat`) to ensure `temporal` and the seeded showcase databases exist without leftover `qa_temporal_db` (rebuilding cleanly if needed):
```bash
python backend/setup_db.py --clean-start
```

#### 3. Start the API & Web Console
```bash
python backend/app.py
```
Open `http://127.0.0.1:8000` in your browser (override bind address with `API_HOST` / `API_PORT` in `.env`).

> **Localhost Security & Caching:** Mutating endpoints (`POST`/`PUT`/`DELETE`) enforce `Content-Type: application/json` (`415` otherwise) and reject cross-origin `Origin` headers (`403`, with default-port normalization and strict `Host` validation). `HEAD` is supported on static assets and `/api/health` (`405` on other `/api/*` endpoints). Static assets return `Cache-Control: no-cache`, and all responses include `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and a strict self-only `Content-Security-Policy` on HTML.

#### 4. Attach Triggers to Any New Table (Zero Schema Changes)
```bash
python attach_table.py <db_name> <table_name>
```

## 8. Web Console Modules
* **Context Selector & Schema Modals:** Switch target database, attached table, branch, and `@actor`, create new tracked databases or tables with the `+ New DB / Table` modal (`INT AUTO_INCREMENT`, `BIGINT AUTO_INCREMENT`, `INT`, `VARCHAR(64)` primary keys + column builder and optional auto-attach via `POST /api/databases` and `POST /api/tables`), or attach existing tables with `Attach Table` (`sp_attach`).
1. **Live / Branch Editor:** Browse and edit rows on `main` (live MySQL table) or isolated branches, and view valid-time record history (`sp_history`).
2. **Time-Travel:** Query any attached table on any branch at any past microsecond (`sp_as_of` returning typed table columns) with one-click recent audit timestamp chips.
3. **Branches & Merge:** Create and close branches (`sp_branch`, `sp_branch_close`), run 3-way diffs (`sp_diff`), execute transactional merges (`sp_merge`), and resolve staged conflicts (`SOURCE`, `TARGET`, or `MANUAL` JSON via `sp_resolve`).
4. **Audit Verifier:** Inspect the append-only `ledger` and run row-by-row SHA-256 chain verification (`sp_verify`).

## 9. Verification & Tests
* **API Integration & Security Suite (10 tests, `test_01`–`test_10`):**
  ```bash
  python backend/test_api.py
  ```
* **Core Engine Stress & Tamper Suite (scripts `01`–`03`):**
  ```bash
  python verify_engine.py
  ```
  > Note: `verify_engine.py` rebuilds `temporal`, `rx_audit_db`, and `demo_inventory_db` from scripts `01`–`03`. Re-run `python backend/setup_db.py --fresh --with-qa` (or `--clean-start`) afterward to restore scripts `04`–`06` and seeded data.

* **Follow-up Checklist (Tarun-owned CLI/verification scripts — not modified here per §5):**
  * `attach_table.py`: reject empty CLI arguments (`db_name`/`table_name`) and reuse `backend/db.py:load_dotenv`.
  * `verify_engine.py`: verify `01`–`03` SQL files exist before `DROP DATABASE IF EXISTS temporal`, and reuse `backend/db.py` (`load_dotenv`, `execute_sql_script`).

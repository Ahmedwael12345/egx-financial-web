# EGX Financial Web

## Objective
`egx-financial-web` is a clean-slate financial analytics platform for Egyptian Exchange (EGX) listed companies. It replaces ad-hoc scripts and desktop BI files with a structured Python 3.11+ backend, PostgreSQL storage (via `psycopg` 3), automated financial ratio/metric calculations, a FastAPI service layer, and a web frontend.

## Proposed Architecture
- **Database (`src/egx_financial_web/db/`, `sql/`)**: PostgreSQL schema and connection management using `psycopg` 3.
- **ETL Pipeline (`src/egx_financial_web/etl/`)**: Ingestion, validation, and normalization of financial statements and market data.
- **Financial Analytics (`src/egx_financial_web/analytics/`)**: Calculation of financial ratios, growth metrics, and company comparisons.
- **API Layer (`src/egx_financial_web/api/`)**: FastAPI endpoints serving structured financial data and analytics to the frontend.
- **Frontend (`frontend/`)**: Web interface for exploring company financials, ratios, and trends.

## Quarterly acquisition

```python
from egx_financial_web.etl import acquire_financials

result = acquire_financials(market="EGX", ticker="SWDY")
```

EGX quarterly statements come directly from StockAnalysis. The result contains in-memory
statements, source metadata, and per-statement errors. Percentages are stored in percentage
points with a percentage value type. `egx_financial_db` is a reference database.
Persistence in the web project's database is a later phase.

## Canonical observations

`to_gold(to_silver(result))` maps reviewed EGX StockAnalysis labels to reported concepts.
Unmapped and conflicting candidates retain their Silver provenance. Row units and period
basis carry evidence without rescaling values or deriving financial metrics.

For the analysis phase, preserve signed CapEx when defining free cash flow, document the
earnings period and balance averaging for ROA and ROE, and review a COGS-based inventory
turnover definition. Keep SWDY FY2025 Operating Income reported annual (25,207) separate
from the displayed quarter sum (25,187), a 20 million EGP difference.

## Financial analysis

Use `from egx_financial_web.analytics import analyze_financials` and
`analysis = analyze_financials(gold)`. The in-memory engine returns reported observations,
debt to assets, quarterly revenue, operating income and net income growth, operating and net
margins, signed-CapEx free cash flow, cash-flow margins, and guarded four-quarter TTM flows.
Quarterly comparisons use the audited SWDY calendar and period evidence.
Unavailable results carry a reason. Blocked metrics such as EBITDA, ROE, and quick ratio
are intentionally deferred.

## Database configuration

Export these variables in the process environment. Use `.env.example` as a reference and
keep real credentials in your local environment or an ignored `.env` file. The connection
module reads exported variables.

| Variable | Database | Required role |
| --- | --- | --- |
| `SOURCE_DATABASE_URL` | `egx_financial_db` | Dedicated SELECT-only role with access to the Gold tables and no ownership or write privileges |
| `TARGET_DATABASE_URL` | `egx_web_dev` | Separate development role with write privileges scoped to this database |

Use `connect_source()` and `connect_target()` from `egx_financial_web.db.connection` as
transaction context managers. Both verify the database name before yielding a connection.
The source also requires a read-only transaction, while the target requires a read-write
transaction. Both databases and their roles are provisioned separately.

## PostgreSQL persistence

Export the operator-only `TARGET_MIGRATION_DATABASE_URL` from a separate ignored
`.env.migration` file or secret store, then run
`PYTHONPATH=src python -m egx_financial_web.db.migrate` from the repository root.
The migration role owns the target schema. Runtime uses the separate
`TARGET_DATABASE_URL` role. Both connections are guarded to `egx_web_dev`.

`egx_financial_web.db.refresh.refresh_company()` uses `CACHE_TTL_SECONDS` and
`REFRESH_LEASE_SECONDS`. It acquires StockAnalysis statements outside database
transactions, stores immutable parsed revisions and refresh history, and advances
accepted statement pointers. `hydrate_run()` in `db.repository` reloads one run
for Silver, Gold, and analysis. Integration tests are opt-in with
`EGX_PERSISTENCE_INTEGRATION_TESTS=1` on an isolated `egx_web_dev` instance.

## Development Phases
1. **Step 1 — Project Initialization**: Directory structure, `pyproject.toml`, `.env.example`, `.gitignore`, and `README.md`.
2. **Step 2 — Database Schema & Connection**: PostgreSQL schema design (`sql/`) and `psycopg` 3 connection/session layer (`db/`).
3. **Step 3 — ETL & Data Ingestion**: Structured ingestion and validation pipelines (`etl/`).
4. **Step 4 — Financial Analytics**: Core financial ratio and metric calculations (`analytics/`).
5. **Step 5 — API & Frontend**: FastAPI endpoints (`api/`) and web UI (`frontend/`).
6. **Step 6 — Testing & Deployment**: Unit/integration tests (`tests/`) and production readiness.

## Financial API

For local startup, follow the [daily workflow](#daily-local-workflow).

- `GET /api/v1/companies/{market}/{ticker}/dashboard` returns quarterly statements and analysis.
- `GET /health/live` checks the process. `GET /health/ready` checks the guarded target and its schema.

Fresh requests read PostgreSQL. Cold and stale requests may perform a bounded refresh.
A concurrent cold request can return `202` with `Retry-After`. A failed refresh can
return usable stale data. Statement timestamps can differ after partial publication.
Derived metrics use one accepted acquisition run.

Financial values are decimal strings. Unavailable values are null with a reason.
Derived ratios are fractions. Dashboard responses use `Cache-Control: no-store`.

Use `.env.example` for `CACHE_TTL_SECONDS`, `REFRESH_LEASE_SECONDS`,
`REFRESH_DEADLINE_SECONDS`, `REFRESH_RETRY_COOLDOWN_SECONDS`, and the
`DB_*_TIMEOUT_*` settings. The lease must exceed the deadline with room for
publication. For a separate development frontend, set
`CORS_ALLOWED_ORIGINS=http://localhost:5173` or the actual client origin.
The default allows no cross-origin clients. Configure reverse-proxy request
rate and concurrency limits before exposing the API publicly.

## Daily local workflow

Run these commands from the repository root. Use the existing PostgreSQL 14 project
cluster for `egx_web_dev` on port `55436`. A separate PostgreSQL instance may be
listening on `5432`.

1. Check the project cluster:

   ```sh
   pg_bin=/opt/homebrew/opt/postgresql@14/bin
   pg_dir="$PWD/.cache/phase6-postgres"
   "$pg_bin/pg_ctl" -D "$pg_dir/data" status
   ```

   If it is stopped and the existing data directory contains `PG_VERSION` for
   PostgreSQL 14, start it with the project socket directory:

   ```sh
   "$pg_bin/pg_ctl" -D "$pg_dir/data" -l "$pg_dir/server.log" \
     -o "-h 127.0.0.1 -p 55436 -k \"$pg_dir\"" -w start
   ```

   If the data directory is missing, stop and locate the existing cluster. Never
   initialize a new cluster as part of daily startup.

2. In the backend terminal, activate the project's Python environment and export
   the runtime `TARGET_DATABASE_URL` for `egx_web_dev` on port `55436` from ignored
   local configuration. Start FastAPI with request diagnostics enabled:

   ```sh
   PYTHONPATH=src LOG_LEVEL=INFO CORS_ALLOWED_ORIGINS=http://localhost:5173 \
     uvicorn egx_financial_web.api.app:create_app --factory --host 127.0.0.1 --port 8000
   ```

   The backend terminal logs the request ID, company key when available, HTTP
   status, cache and refresh outcomes, and duration. Check both health endpoints
   before opening the dashboard:

   ```sh
   curl -fsS http://127.0.0.1:8000/health/live
   curl -fsS http://127.0.0.1:8000/health/ready
   ```

3. In another terminal, run `npm --prefix frontend ci` if dependencies need installing.
   Then start Vite and open [http://localhost:5173](http://localhost:5173).

   ```sh
   VITE_API_BASE_URL=http://127.0.0.1:8000 npm --prefix frontend run dev
   ```

4. Use Ctrl+C in the Vite and FastAPI terminals to stop them. PostgreSQL can stay
   running. To stop only the project cluster, run
   `"$pg_bin/pg_ctl" -D "$pg_dir/data" -m fast -w stop` in the shell from step 1.

See [frontend/README.md](frontend/README.md) for frontend configuration and checks.

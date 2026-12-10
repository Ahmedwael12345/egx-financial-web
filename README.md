# EGX Financial Web

## Objective
`egx-financial-web` is a clean-slate financial analytics platform for Egyptian Exchange (EGX) listed companies. It replaces ad-hoc scripts and desktop BI files with a structured Python 3.11+ backend, PostgreSQL storage (via `psycopg` 3), automated financial ratio/metric calculations, a FastAPI service layer, and a web frontend.

## Proposed Architecture
- **Database (`src/egx_financial_web/db/`, `sql/`)**: PostgreSQL schema and connection management using `psycopg` 3.
- **ETL Pipeline (`src/egx_financial_web/etl/`)**: Ingestion, validation, and normalization of financial statements and market data.
- **Financial Analytics (`src/egx_financial_web/analytics/`)**: Calculation of financial ratios, growth metrics, and company comparisons.
- **API Layer (`src/egx_financial_web/api/`)**: FastAPI endpoints serving structured financial data and analytics to the frontend.
- **Frontend (`frontend/`)**: Web interface for exploring company financials, ratios, and trends.

## Development Phases
1. **Step 1 — Project Initialization**: Directory structure, `pyproject.toml`, `.env.example`, `.gitignore`, and `README.md`.
2. **Step 2 — Database Schema & Connection**: PostgreSQL schema design (`sql/`) and `psycopg` 3 connection/session layer (`db/`).
3. **Step 3 — ETL & Data Ingestion**: Structured ingestion and validation pipelines (`etl/`).
4. **Step 4 — Financial Analytics**: Core financial ratio and metric calculations (`analytics/`).
5. **Step 5 — API & Frontend**: FastAPI endpoints (`api/`) and web UI (`frontend/`).
6. **Step 6 — Testing & Deployment**: Unit/integration tests (`tests/`) and production readiness.

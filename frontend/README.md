# Local financial dashboard

Use a supported Node.js release for the locked Vite version. Development was verified on Node.js 26.

1. Start the existing PostgreSQL instance that hosts `egx_web_dev`.
2. In a shell at the repository root, export the runtime `TARGET_DATABASE_URL` and set `CORS_ALLOWED_ORIGINS=http://localhost:5173`. Keep credentials in ignored local configuration.
3. Start FastAPI:

   ```sh
   PYTHONPATH=src uvicorn egx_financial_web.api.app:create_app \
     --factory --host 127.0.0.1 --port 8000
   ```

4. In another shell at the root:

   ```sh
   cp frontend/.env.example frontend/.env.local
   npm --prefix frontend ci
   npm --prefix frontend run dev
   ```

Open `http://localhost:5173`. For a different Vite hostname, allow its exact origin in the API configuration. The browser uses `VITE_API_BASE_URL` as the API origin and appends `/api/v1`. An empty value uses the browser’s origin. Vite environment values are public and must contain no credentials.

Search by market and ticker or share a search URL such as `/?market=EGX&ticker=SWDY`. An eligible cold or stale lookup can trigger a provider refresh. The dashboard preserves reported scales, statement-level retrieval times, and availability reasons. Derived metrics use the API’s analysis capture.

Run deterministic tests, the TypeScript check, and the production build from the repository root:

```sh
npm --prefix frontend test
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

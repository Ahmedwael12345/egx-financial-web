# Local financial dashboard

Use a supported Node.js release for the locked Vite version. Development was verified on Node.js 26.

Follow the [daily local workflow](../README.md#daily-local-workflow) for PostgreSQL, FastAPI, and Vite.

For a different Vite hostname, allow its exact origin in the API configuration. The browser uses `VITE_API_BASE_URL` as the API origin and appends `/api/v1`. An empty value uses the browser’s origin. Vite environment values are public and must contain no credentials.

Search by market and ticker or share a search URL such as `/?market=EGX&ticker=SWDY`. An eligible cold or stale lookup can trigger a provider refresh. The dashboard preserves reported scales, statement-level retrieval times, and availability reasons. Derived metrics use the API’s analysis capture.

Run deterministic tests, the TypeScript check, and the production build from the repository root:

```sh
npm --prefix frontend test
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

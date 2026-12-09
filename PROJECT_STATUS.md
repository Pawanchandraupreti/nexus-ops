# Project Status

## Local startup fix (2026-12-09)

- Fixed the Docker backend startup failure on Windows checkouts: Docker had copied a CRLF `entrypoint.sh`, causing the Linux container to fail with `exec /app/entrypoint.sh: no such file or directory`.
- The local backend Dockerfile normalizes the entrypoint to LF before making it executable. `.gitattributes` also enforces LF checkout for shell scripts.
- Verification passed: Compose reports PostgreSQL, backend and frontend healthy; `/health` and `/health/db` return `ok`; dashboard returns HTTP 200; live monitoring reports Docker available and discovers 21 containers.

## Demo incident cleanup and scenarios

- Removed 7 incidents whose names matched the project’s explicit `aiops-stage<number>-...` acceptance/demo naming convention; PostgreSQL cascaded only their linked analysis and recovery records.
- Removed the four remaining stopped matching test containers (`aiops-stage3-acceptance`, `aiops-stage4-acceptance`, `aiops-stage5-acceptance`, `aiops-stage7-demo`); inspection confirmed none had mounted volumes.
- Added reproducible Docker demo workloads under `examples/demo`: startup exception, unhealthy simulated dependency, and memory-threshold scenarios. These use real Docker container states/logs, not inserted incident fixtures; the memory workload has a 192 MiB container limit.
- Other Docker stacks and unrelated stopped containers/images were left intact pending review because the local inventory includes other project names and persistent database containers.
- Verification passed: the demo stack created live `container_stopped` (captured traceback), `container_unhealthy` (HTTP 503 simulated database dependency), and `memory_threshold` (90.3% of 192 MiB) incidents in PostgreSQL; all are visible through the dashboard API.
- A Gemini request for the exception sample returned a schema mismatch (HTTP 502); the underlying incident data/logs and monitoring still work. AI analysis for these samples needs a provider/schema retry or a manual Analyze action.
- Removed two additional old random-name containers (`silly_pare`, `htht`), their incident rows, their now-unreferenced Ubuntu/Apache images, and two unused AIOps build images. Docker image storage decreased from 21.81 GB to 21.04 GB; the running local app and demo images remain available.
- Preserved four other stopped containers and their incidents: two PostgreSQL containers have data volumes, one is a user Compose website, and one is labeled as a DevSecOps training app. Their purpose/data should be confirmed before removal. Most other large unreferenced images are also labeled for separate projects and remain untouched.

## Current stage: Stage 7 — Complete Project Integration and Deployment (complete)

### Delivered

- FastAPI backend with Docker SDK and psutil monitoring, periodic snapshot broadcasting, incident detection, sanitized log capture, Gemini analysis, authenticated allowlisted restart and audit history.
- PostgreSQL persistence via SQLAlchemy and Alembic for incidents, AI analyses and recovery attempts.
- React + TypeScript + Vite dashboard with Overview, Containers, Incidents, AI Analysis, Recovery and Analytics views; Recharts visualizations and responsive layout.
- Stage 7 production frontend image uses a multi-stage build and Nginx. Nginx proxies API, health, OpenAPI and WebSocket routes to FastAPI; dashboard defaults to same-origin URLs. Vite has a local development proxy.
- Backend startup runs Alembic migrations before Uvicorn. Compose includes DB, backend and frontend health checks plus a persistent PostgreSQL volume.
- Compose publishes the frontend and optional DB port on loopback by default, and exposes the Docker socket only to the backend.
- `.env.example`, architecture and API contract, Windows PowerShell setup/run/test/deployment commands, demonstration scenarios, security notes and GitHub hygiene guidance are documented in README.

### Stage acceptance and verification

- Frontend Vitest: passed, 1 test file / 1 test.
- Frontend TypeScript production build: passed. Vite reports the existing Recharts bundle-size advisory (~675 kB minified).
- Backend Ruff lint: passed.
- Backend pytest: 34 passed in the Linux Docker test image (including the regression for malformed stats from one container).
- Compose syntax validation passed; PostgreSQL, backend and Nginx frontend all report healthy. Alembic revisions through `20261201_0004` applied automatically.
- `/health` and `/health/db` pass through Nginx. The monitoring API discovered 21 actual Docker containers; the dashboard rendered live host and container metrics.
- Live stopped-container acceptance passed: disposable `aiops-stage7-demo` generated a persisted `container_stopped` incident. Its error log masked both dummy `password` and `api_key` values as `[REDACTED]`.
- Live Gemini acceptance passed against the stored sanitized incident: schema-valid analysis returned `container_stopped`, `critical`, confidence `0.75`, evidence-based uncertainty, and was stored for retrieval.
- Live authenticated recovery passed with a temporary token and temporary exact-name allowlist: the restart outcome was `succeeded`, Docker reported `running`, and the incident was persisted as `resolved`. Normal backend configuration was restored after the check.
- Live unhealthy detection passed with a disposable failing health check: Docker reported `unhealthy` and the stored incident category was `container_unhealthy` with high severity.
- Live failed recovery passed with a disposable stopped target removed before recovery: the authorized endpoint rejected the stale Docker target and the protected audit history recorded `outcome=failed`.
- Nginx WebSocket proxy delivered a live monitoring snapshot; dashboard accessibility state reported Docker online and stream active.
- Unit/service tests cover restart-count changes, CPU/memory thresholds, log sanitization, insufficient AI evidence and recovery timeout/failure. CPU/memory threshold injection and insufficient-evidence were not repeated against the live Compose deployment.
- The Stage 7 dashboard is running at `http://localhost:5175` and was opened for manual review. The disposable `aiops-stage7-demo` container is left stopped so its resolved incident and captured evidence remain visible for review.

### Known limitations

- Docker socket access grants broad host control to the backend; run on a trusted host and keep recovery limited to exact allowlisted names.
- Compose serves HTTP for local use. Public deployments need TLS termination, restricted ingress, managed secrets and database backups.
- Recovery uses one shared bearer token and configured operator name; there is no identity provider or per-user RBAC.
- Host metrics refer to the Docker host. Docker health status is only meaningful for containers with a health check.
- Snapshot updates use WebSocket; incidents refresh through periodic HTTP polling.
- Gemini diagnosis requires a valid configured key, model availability and network access. Analysis is advisory and commands are never executed.
- This workspace currently has no `.git` repository metadata; GitHub publication instructions are documented, but a remote/repository was not created.

### Handoff

- Stage 7 is complete. The dashboard is open at `http://localhost:5175` for the requested manual review. Before public deployment, configure TLS ingress, review/rotate development credentials, set a narrowly scoped recovery allowlist, and plan database backups.

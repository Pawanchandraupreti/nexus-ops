# Nexus Ops — AIOps Incident Analyzer

Nexus Ops monitors the Docker Engine and host resources, detects container incidents, captures and masks relevant logs, requests a structured diagnosis from Google Gemini, and allows an authenticated operator to restart an explicitly allowlisted container. AI output is advisory: suggested commands are never executed. The backend uses FastAPI, SQLAlchemy, Alembic and PostgreSQL; the responsive React dashboard consumes the same-origin HTTP and WebSocket APIs.

## Architecture

```text
Browser ── HTTP / WebSocket ──> Nginx (React static build)
                                      │ /api, /health, /ws
                                      ▼
                                FastAPI backend ── Docker SDK ──> Docker Engine
                                      │
                                      ├── psutil host metrics
                                      ├── Gemini API (optional; secret stays server side)
                                      └── SQLAlchemy/Alembic ──> PostgreSQL volume
```

Monitoring, incident detection, log sanitization, AI analysis and remediation are separate backend services. The Docker socket is mounted only into the backend. Access to the socket is effectively host-level privilege; restrict access to the host and keep the backend on a trusted machine/network. Nginx exposes only the frontend port on loopback by default. For a public deployment, place it behind a TLS-enabled ingress, set strong credentials, restrict ingress and configure backups.

## Requirements and setup (Windows PowerShell)

Install Docker Desktop with Linux containers enabled. Docker Desktop trusts Docker Hub's TLS certificate by default. From the repository root:

```powershell
Copy-Item .env.example .env
$password = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
$operatorToken = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(36))
(Get-Content .env -Raw).Replace('replace_with_a_long_random_password', $password).Replace('replace_with_a_random_operator_token_at_least_32_chars', $operatorToken) | Set-Content .env
```

Edit `.env` locally. To enable Gemini, set `GEMINI_API_KEY` (never paste it into chat or commit `.env`). Configure `RECOVERY_ALLOWED_CONTAINER_NAMES` with the exact container names that operators may restart. Leave it empty to disable recovery targets. Keep `AIOPS_OPERATOR_TOKEN` private. `.env.example` contains placeholders only.

Start all services and view logs:

```powershell
docker compose up --build -d
docker compose ps
docker compose logs -f backend
```

Open <http://localhost:5175>. Health checks are <http://localhost:5175/health> and <http://localhost:5175/health/db>; API documentation is at <http://localhost:5175/docs>. The UI uses same-origin proxy routes. PostgreSQL is persisted in the `postgres_data` volume and published only on host loopback port 5442 for optional local development access; change `DB_PORT` if occupied. Migrations run automatically before the API starts.

Stop without deleting data: `docker compose down`. To remove the local database volume too: `docker compose down -v` (destructive). Rebuild after source changes with `docker compose up --build -d`.

### Run frontend/backend outside Compose (optional development workflow)

Use the compose database (`docker compose up -d db`), whose host port is loopback-only `5442`, and install backend/frontend dependencies:

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

In another terminal:

```powershell
cd frontend
npm ci
npm run dev
```

Vite proxies `/api`, `/health` and `/ws` to `http://localhost:8000` by default. Set `VITE_API_PROXY_TARGET` to change the backend origin.

## API contract

| Method | Path | Purpose | Authorization |
| --- | --- | --- | --- |
| GET | `/health` | API liveness | Public |
| GET | `/health/db` | Database readiness | Public |
| GET | `/api/v1/monitoring` | Latest host and container snapshot | Public |
| GET | `/api/v1/monitoring/containers` | Discovered containers and metrics | Public |
| GET | `/api/v1/monitoring/containers/{id}/logs?tail=200` | Container log view (sanitized) | Public |
| GET | `/api/v1/monitoring/host` | Host CPU, RAM and disk metrics | Public |
| WS | `/ws/monitoring` | Periodic monitoring snapshots | Public |
| GET | `/api/v1/incidents?limit=100` | Incident history | Public |
| GET | `/api/v1/incidents/{incident_id}` | Incident details and evidence | Public |
| POST | `/api/v1/incidents/{incident_id}/analyze` | Request/store Gemini diagnosis | Public (key remains server-side) |
| GET | `/api/v1/incidents/{incident_id}/analysis` | Saved diagnosis | Public |
| POST | `/api/v1/incidents/{incident_id}/recover` | Confirmed allowlisted restart | Bearer operator token |
| GET | `/api/v1/incidents/{incident_id}/recovery-attempts` | Recovery audit trail | Bearer operator token |
| GET | `/api/v1/analytics/summary?days=30` | Incident and recovery metrics | Bearer operator token |

Recovery requests require `Authorization: Bearer <AIOPS_OPERATOR_TOKEN>` and JSON `{ "operation": "restart", "container_id": "<64-character Docker ID>", "confirm": true }`. Backend configuration must allowlist the exact container name. Only Docker SDK restart is supported; no shell command is accepted. OpenAPI is the authoritative schema reference.

## Demonstration workflow

First configure the test target name (e.g. `aiops-demo`) in `RECOVERY_ALLOWED_CONTAINER_NAMES`, the operator token, and optionally the Gemini key in `.env`, then restart Compose. Use a throwaway container only; do not allowlist important workloads for a demo.

1. **Normal operation:** create a test container with a health check and inspect the dashboard container table, host/container metrics, `GET /api/v1/monitoring`, and `docker compose logs -f backend`.
2. **Stopped/crashed detection:** stop the test container with `docker stop aiops-demo`. Within the configured monitor interval, check the incident list and the `incidents` table. The incident captures sanitized relevant logs.
3. **Unhealthy detection:** run a disposable test service whose Docker health check fails repeatedly. Its unhealthy state should create an incident. Remove it after the demo.
4. **CPU/memory thresholds:** run a disposable stress workload with resource limits, lower the thresholds in `.env` for the demo, and wait for the configured consecutive samples. Return thresholds to normal afterward.
5. **Exception and masking:** write an exception plus dummy strings such as `password=demo-secret` and `api_key=demo-key` to a throwaway container log; inspect captured incident evidence and verify those values are masked. Never use real credentials in demo logs.
6. **Gemini diagnosis:** select an incident and choose **Analyze incident**. Review severity, confidence, evidence, uncertainty and recommendations. If evidence is empty or weak, the response should explicitly state uncertainty instead of inventing a diagnosis. Gemini requires a valid key, network access and an available configured model.
7. **Successful recovery:** with the disposable target allowlisted, open Recovery, enter the operator token, select its open incident, confirm restart, and verify the recorded outcome and actual Docker health/status.
8. **Failed recovery:** use a disposable allowed target that exits immediately after each start or otherwise fails its health check; submit a confirmed restart and verify a failed/timeout audit result. Never induce failure on a production workload.
9. **Real-time updates:** keep Overview open while stopping/restarting a disposable container. Container snapshots arrive over WebSocket; incident history refreshes periodically and appears without a page reload.

The detection, sanitization, diagnosis, recovery and storage paths have automated unit/service tests. This workflow exercises the live Docker daemon, DB and external Gemini dependency; results depend on local Docker/Gemini configuration.

## Tests

Backend (PowerShell):

```powershell
cd backend
python -m pip install -e ".[dev]"
python -m pytest -q
python -m ruff check app tests
```

Frontend:

```powershell
cd frontend
npm ci
npm test
npm run build
```

Compose smoke checks (from the repository root):

```powershell
docker compose config --quiet
docker compose up --build -d
docker compose ps
Invoke-RestMethod http://localhost:5175/health
Invoke-RestMethod http://localhost:5175/health/db
Invoke-RestMethod http://localhost:5175/api/v1/monitoring
```

## GitHub and operations

Commit `.env.example`, application source, migrations, tests and documentation. Never commit `.env`, API keys, operator tokens, logs containing sensitive information, or local database data. Use GitHub branch protection and required CI checks; store deployment secrets in GitHub Actions secrets or the deployment secret manager. Before publishing, configure a TLS ingress, restrict the Docker host/socket, use a dedicated least-privilege operator token, and test DB restore from backup.

## Known limitations and next improvements

- Host CPU/RAM/disk values describe the host running Docker; container CPU/memory stats are sampled from Docker's live stats endpoint.
- Docker health monitoring depends on a container-defined health check; containers without one report `none`.
- The WebSocket publishes the latest snapshot; incident records are refreshed over HTTP polling, not a separate incident WebSocket event.
- Operator credentials are a single shared bearer token, with no user identity provider, token rotation workflow, or role management yet.
- Gemini availability and model names depend on provider configuration and network access; analysis is advisory and may be unavailable without a key.
- Docker socket access grants broad host control to the backend process. Use a dedicated host and consider a restricted Docker socket proxy for deployments.
- Production HTTPS, external secret management, rate limiting, alert delivery, long-term metric retention, and DB backup/restore automation should be added for multi-user/public deployments.

Suggested future stages: OIDC/RBAC and per-user audit identity; CI build/test workflow; metrics retention and export; alert integrations; production TLS and secret-manager deployment; Ollama provider; Docker socket proxy; load and failure-injection tests.

## Render free-tier demonstration deployment

The `render-deploy` Git branch contains a single Docker image that builds the React dashboard and serves it from FastAPI, plus a Render Blueprint (`render.yaml`) for a free web service and private free PostgreSQL database. The cloud service uses the injected `PORT`, runs Alembic migrations at startup, and reports database readiness at `/health/db`.

This is a **limited public demo**, not a production deployment or full-functionality replacement for local Compose. Render cannot access the Docker Engine running on your computer. The cloud dashboard therefore cannot monitor your local containers or restart them; the recovery allowlist is empty and no Docker socket is mounted. Host metrics, when available, describe only the Render service container. Keep real workloads and sensitive logs out of this demo. Render's free web service can sleep after 15 minutes without inbound traffic and takes time to wake; free PostgreSQL is limited to 1 GB, expires after 30 days, has no backups, and may restart. Free resources do not meet production availability or durability requirements. See [Render's free instance limits](https://render.com/docs/free) and [PostgreSQL backup limits](https://render.com/docs/postgresql-backups).

### Publish and create the Render resources (Windows PowerShell)

1. Create a **private, empty** GitHub repository. This workspace has no Git remote yet. Ensure `.env` remains ignored; only `.env.example` belongs in Git.
2. From the project root, push both branches after reviewing the commit contents:

   ```powershell
   git status --short
   git switch render-deploy
   git add .dockerignore render.yaml README.md PROJECT_STATUS.md docker-compose.yml .env.example backend frontend
   git diff --cached --stat
   git diff --cached --check
   git commit -m "Prepare secured Render demo deployment"
   git remote add origin https://github.com/<your-account>/<your-private-repo>.git
   git push -u origin local-working render-deploy
   ```

   If a remote named `origin` already exists, inspect it with `git remote -v` and update the URL only if it is your intended private repository. Never use `git add .env`.
3. In Render, choose **New → Blueprint**, connect that private repository, and select the `render-deploy` branch. Review `render.yaml` and confirm both resources are on the Free plan before creating them. Render builds the Dockerfile from the repository root context.
4. Render generates `AIOPS_OPERATOR_TOKEN`. Copy it into a password manager when Render first displays it; use it to sign in to the dashboard. If it is no longer available, rotate it in the Render environment settings and redeploy.
5. Gemini diagnosis is optional. Before enabling it, rotate any key used for local development, then add the fresh key as `GEMINI_API_KEY` in the Render service's secret environment settings. Do not add the value to Git, a URL, frontend settings or chat. Without this key, monitoring UI still loads but diagnosis requests cannot contact Gemini.
6. Open the Render service URL. Sign in with the generated operator token. The dashboard auth cookie is HTTP-only, same-site strict and secure on Render; API routes and monitoring WebSocket snapshots require the session. Health checks and the authentication endpoints remain public. The recovery allowlist is intentionally empty, and the backend accepts no shell commands.

### Return to the local working version

Deployment work lives on `render-deploy`; the committed pre-deployment snapshot is `local-working`. To return to the local Compose version at any time:

```powershell
git switch local-working
docker compose up --build -d
```

Return to deployment work with `git switch render-deploy`. Each branch retains its own files and commits. Do not merge the deployment branch into `local-working` unless you intentionally want those changes there.

### Cloud capability boundary

The full monitoring-to-recovery acceptance workflow remains the **local Docker Compose** deployment described above. A hosted version that securely monitors/restarts a local or remote Docker Engine requires a separately designed, authenticated outbound agent with narrowly scoped operations; exposing the Docker socket or an unauthenticated control port is unsafe. A reliable production cloud deployment also needs paid compute, durable PostgreSQL with backups, TLS, rate limiting, identity-based authorization and an operational secret-rotation process. Render's free tier cannot meet those guarantees.

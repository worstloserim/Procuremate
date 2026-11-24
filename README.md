# FinanceFlow AI

FinanceFlow AI answers employees' questions only from the company's finance documents they are allowed to read.
The design is in [docs/DESIGN.md](docs/DESIGN.md) (built system) and [docs/P2P_DESIGN.md](docs/P2P_DESIGN.md) (next phase).

There are two ways to run it on the laptop. Both use the same ports, so only one runs at a time:

- **Native Windows** (as before): `.\scripts\start_demo.ps1`, frontend with `.\scripts\start_frontend.ps1`
  (http://127.0.0.1:5173). See DESIGN.md section 12.
- **Docker**: this page.

---

## Run with Docker

### What runs where

| Profile | Containers | RAM (about) |
| --- | --- | --- |
| `core` (default) | postgres (pgvector, PostgreSQL 18), redis, migrate (one-off), identity, knowledge, chat, human_support, p2p, p2p_worker, nginx | 2.7 GB |
| `full` | core + rabbitmq, minio (+ minio-init), prometheus, grafana | 3 GB |

Ollama stays on Windows (the containers reach it at `http://host.docker.internal:11434`).

| Service | Mode in Docker |
| --- | --- |
| Identity | PostgreSQL only. JWT private key mounted read-only from `JWT_PRIVATE_KEY_HOST_PATH` |
| Knowledge | Files in a local folder on a Docker volume (`/data/files`) and in-process processing, same as native. `STORAGE_BACKEND=s3` in `services\knowledge\.env.docker` switches to MinIO (needs `full`) |
| Chat | Answer cache in the `redis` container, cold storage on a volume (`/data/cold`), Groq key from `services\chat\.env` |
| Human Support | PostgreSQL only (connects as `ff_chat` to `ff_support_db`, same as native) |
| P2P (8005) | PostgreSQL only (user `ff_p2p`, database `ff_p2p_db`). Batch P2P-0: health, metrics, outbox, RT ticket numbers, decision traces; no business endpoints yet. `MAIL_MODE=simulator` |
| P2P worker | Same image as P2P, `python -m app.worker`, no port. Wakes every `P2P_TIMER_INTERVAL_SECONDS` (300) and logs `no timers`; healthy while its heartbeat file is younger than 2 × the interval |
| RabbitMQ | Runs in `full`; no service uses it yet (batch 8) |

### One-time setup

1. Install and start **Docker Desktop** (WSL 2). About 6 GB for WSL is enough.
2. **Ollama** must be running on Windows with `nomic-embed-text` (`ollama pull nomic-embed-text`).
3. Add to the **root `.env`** (next to the keys that are already there; never commit this file):

   | Key | What |
   | --- | --- |
   | `POSTGRES_SUPERUSER_PASSWORD` | Password of the `postgres` superuser inside the Docker database (only used to create the users) |
   | `JWT_PRIVATE_KEY_HOST_PATH` | Full path of the JWT private key file, e.g. the one in `C:\Users\<you>\.financeflow\` |
   | `NGINX_PORT` (optional) | Gateway port. Default 80; `docker_up.ps1` picks 8080 by itself when Windows already uses 80 |
   | `MINIO_IMAGE`, `MINIO_MC_IMAGE` (optional) | Images for the `full` profile, see "Known limits" |

   | `P2P_DB_PASSWORD` | Password of the P2P database user `ff_p2p` (see "P2P service" below) |

   Already used from the root `.env`: `IDENTITY_DB_PASSWORD`, `KNOWLEDGE_DB_PASSWORD`, `CHAT_DB_PASSWORD`,
   `SUPPORT_DB_PASSWORD`, `AUDIT_DB_PASSWORD`, `INTERNAL_SERVICE_KEY`, `RABBITMQ_USER`, `RABBITMQ_PASSWORD`,
   `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`. A missing key stops compose with a message
   that names it. **Database passwords: letters, digits and `- _ . ~` only.** Compose puts them into a database
   URL unchanged, so `@ / : # ? %` or a space break the address inside the containers.
   [.env.example](.env.example) lists every key with placeholders only.

   `services\<name>\.env.docker` files (container hostnames, no secrets) are made from `.env.docker.example`
   by `docker_up.ps1`.

### Start, check, fill, stop

Run in PowerShell from the project folder (`C:\finance_support`):

```powershell
# Switch from native to Docker: stops the native PostgreSQL / Memurai / Grafana services and the
# uvicorn, Vite and Prometheus processes, then starts Docker. Needs PowerShell "Run as Administrator".
.\scripts\use_docker.ps1                 # core
.\scripts\use_docker.ps1 -Profile full   # with rabbitmq, minio, prometheus, grafana

# Or, when the native copies are already stopped:
.\scripts\docker_up.ps1                  # builds the images and waits until all services are ready
.\scripts\docker_up.ps1 -Profile full

# Check everything (health, gateway routes, blocked internal endpoints, Redis, Ollama from Docker)
.\scripts\docker_smoke.ps1

# The Docker database starts EMPTY: create the first admin and load the test policies (seed\policies)
.\scripts\docker_seed.ps1 -AdminEmail you@company.com

# Stop (data stays in Docker volumes)
.\scripts\docker_down.ps1

# Back to native (as Administrator): docker down, start the Windows services, then start_demo.ps1
.\scripts\use_native.ps1
```

Plain compose works too: `docker compose up -d` (core) or `docker compose --profile full up -d`.

### Addresses

| What | Address |
| --- | --- |
| App (React: chat, support desk, documents, users, retention) | http://localhost (or http://localhost:8080) |
| Services directly (API docs at `/docs`) | http://127.0.0.1:8001 … 8005 |
| Grafana / Prometheus (`full`) | http://localhost:3000 (user `admin`, `GRAFANA_ADMIN_PASSWORD`) / http://127.0.0.1:9090 |
| RabbitMQ UI / MinIO console (`full`) | http://localhost:15672 / http://localhost:9001 |
| PostgreSQL / Redis from Windows | 127.0.0.1:5432 / 127.0.0.1:6379 |

The old HTML pages (`/demo`, `/agent`, `/admin`) were removed on 19 Nov; the React app replaces them
(Chat screen, Support desk, Documents / Users / Retention).

**Gateway routes:** `/api/<service>/...` works exactly like the Vite proxy. Direct paths: `/auth`, `/users`,
`/.well-known`, `/admin/users` → Identity; `/v1`, `/admin/retention-policies`, `/admin/usage` → Chat (streaming not buffered);
`/documents`, other `/admin` → Knowledge; `/handoffs`, `/agent` → Human Support; `/api/p2p/...` → P2P
(prefix removed; also in the Vite proxy). Internal endpoints give 404 at
the gateway: `/search`, `/citations/validate`, `/metrics`, `POST /handoffs` (they stay reachable on the service
ports for Chat and Prometheus).

### P2P service (port 8005)

Design: [docs/P2P_DESIGN.md](docs/P2P_DESIGN.md) sections 10, 11 and 14. Code in `services\p2p` (API) and
`services\p2p\app\worker.py` (timer worker).

One-time database setup with [scripts/setup_p2p.ps1](scripts/setup_p2p.ps1). Add `P2P_DB_PASSWORD` to the root
`.env` first (letters, digits and `- _ . ~` only; the script refuses other characters).

```powershell
.\scripts\setup_p2p.ps1 -Target docker    # Docker postgres (also for an OLD volume: init.sh runs only on an empty one)
.\scripts\setup_p2p.ps1 -Target native    # native PostgreSQL 18; asks for the postgres superuser password
.\scripts\setup_p2p.ps1 -Target docker -UpdatePassword   # after changing P2P_DB_PASSWORD
```

It is idempotent: role `ff_p2p` and database `ff_p2p_db` are created only when missing. It never prints a
password. It writes `services\p2p\.env` (only `DATABASE_URL`, host `127.0.0.1`) and runs `alembic upgrade head`.
Without `-UpdatePassword`, an existing role and an existing `services\p2p\.env` are kept as they are.

Tests (inside `services\p2p`): `..\..\.venv\Scripts\python.exe -m pytest -q`. They use the dev `ff_p2p_db`
(each test runs in a transaction that is rolled back). The ticket-number tests really take numbers from
`rt_ticket_seq`, so the dev database's RT numbers get gaps. That is by design: numbers are never reused, and
gaps are allowed.

Native run: `start_all.ps1` / `start_demo.ps1` start P2P on 8005 and the worker in its own window
(`logs\p2p.log`, `logs\p2p_worker.log`); `stop_demo.ps1` stops both.

### Known limits

- **Retention jobs do not run in Docker yet.** On Windows they run through Task Scheduler (`run_retention.ps1`)
  against the native services. A scheduler container comes later. Until then, run them by hand if needed
  (same jobs as `run_retention.ps1`):
  `docker compose exec identity python -m app.jobs housekeeping`,
  `docker compose exec chat python -m app.jobs retention`,
  `docker compose exec knowledge python -m app.jobs housekeeping`,
  `docker compose exec human_support python -m app.jobs housekeeping` (add `--dry-run` to only count).
- **MinIO images:** MinIO stopped publishing free images on Docker Hub and quay.io (`minio/minio`, `minio/mc`
  cannot be pulled, Nov 2026). The `full` profile therefore fails at the MinIO step until an image is chosen and set
  in `MINIO_IMAGE` / `MINIO_MC_IMAGE`. `core` is not affected. Start the other `full` parts with
  `docker compose --profile full up -d rabbitmq prometheus grafana`.
- **Port clashes:** native PostgreSQL (5432), Memurai (6379) and Grafana (3000) must be stopped first
  (`use_docker.ps1`). To keep a native one running, move the Docker port in `.env`: `DOCKER_PG_PORT`,
  `DOCKER_REDIS_PORT`, `DOCKER_GRAFANA_PORT`, `DOCKER_PROMETHEUS_PORT`. Some ports (e.g. 53000) are reserved by
  Windows; pick another if Docker says "access permissions".
- **Ollama not reachable from Docker:** `docker_smoke.ps1` says so. Set the Windows user environment variable
  `OLLAMA_HOST=0.0.0.0`, quit Ollama from the tray and start it again.
- **Library versions:** the images install `docker/requirements.lock.txt` (exact versions of the working `.venv`).
  After changing `requirements.txt`, regenerate it:
  `.venv\Scripts\python.exe -m pip freeze --exclude-editable > docker\requirements.lock.txt` (keep the header lines).

### Moving existing native data into Docker later (not done yet)

The Docker database starts empty. When you want the native data inside Docker:

```powershell
# 1. With the NATIVE PostgreSQL running: one dump file per database (asks for each user's password)
$pg = "C:\Program Files\PostgreSQL\18\bin"
New-Item -ItemType Directory -Force C:\financeflow\dumps | Out-Null
& "$pg\pg_dump.exe" -h 127.0.0.1 -U ff_identity  -Fc -f C:\financeflow\dumps\identity.dump  ff_identity_db
& "$pg\pg_dump.exe" -h 127.0.0.1 -U ff_knowledge -Fc -f C:\financeflow\dumps\knowledge.dump ff_knowledge_db
& "$pg\pg_dump.exe" -h 127.0.0.1 -U ff_chat      -Fc -f C:\financeflow\dumps\chat.dump      ff_chat_db
& "$pg\pg_dump.exe" -h 127.0.0.1 -U ff_chat      -Fc -f C:\financeflow\dumps\support.dump   ff_support_db

# 2. Switch to Docker (.\scripts\use_docker.ps1), then stop only the four services, keep postgres running
docker compose stop identity knowledge chat human_support nginx

# 3. Copy the dumps in and restore (--clean replaces the empty tables made by migrate)
docker compose cp C:\financeflow\dumps postgres:/tmp/dumps
docker compose exec postgres pg_restore -U postgres --clean --if-exists --no-owner --role=ff_identity  -d ff_identity_db  /tmp/dumps/identity.dump
docker compose exec postgres pg_restore -U postgres --clean --if-exists --no-owner --role=ff_knowledge -d ff_knowledge_db /tmp/dumps/knowledge.dump
docker compose exec postgres pg_restore -U postgres --clean --if-exists --no-owner --role=ff_chat      -d ff_chat_db      /tmp/dumps/chat.dump
docker compose exec postgres pg_restore -U postgres --clean --if-exists --no-owner --role=ff_chat      -d ff_support_db   /tmp/dumps/support.dump

# 4. Uploaded files and cold storage (folders from STORAGE_DIR / COLD_STORAGE_DIR of the native .env files)
docker compose cp <native STORAGE_DIR>\. knowledge:/data/files
docker compose cp C:\financeflow\cold\. chat:/data/cold

# 5. Start again and check
docker compose up -d
.\scripts\docker_smoke.ps1
```

Inside the container `pg_restore` runs as the local `postgres` user, so no password is typed there.
Delete `C:\financeflow\dumps` afterwards: the dumps contain user data.

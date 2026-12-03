# FinanceFlow AI: project brief for Claude

FinanceFlow AI answers employees' questions only from the company's finance documents they are allowed to read.
The agreed design is in `docs/DESIGN.md` (the source of truth). Read the section for the service you are working on
before writing code. Check your work against `docs/DESIGN_CHECKLIST.md`.
The owner is learning the project and must be able to explain it, so keep code simple and explain your choices.

## Working rules

- Do not change the design on your own. If something in `docs/DESIGN.md` is wrong or impossible, stop and say so
  in plain words, with the options, and wait for the owner's decision. When a change is agreed, update `docs/DESIGN.md`.
- Explain in Hinglish, in simple words. Say what a piece does in two or three sentences and how to test it.
- Write a test with each piece. Report the real test result. Never say something works if it was not run.
- Prefer simple, readable code. No new libraries without asking.
- Never put secrets in code, logs, chat messages or git. Never ask the owner to paste a password, token or API key.
  Settings come from `.env` files through each service's `app/settings.py`.
- Git is not used yet. Before `git init`, create a `.gitignore` for `.env`, `.venv`, `logs`, `__pycache__`, `*.egg-info`.

## Architecture in one paragraph

Four FastAPI services run today: Identity (8001: login, roles, JWT, JWKS), Knowledge (8002: documents, versions,
access by role, chunks, hybrid search, citation checks), Chat (8003: the question pipeline as one LangGraph graph,
conversations, memory, answer cache, escalation offers, retention jobs) and Human Support (8004: shared queue,
claims, agent replies). One PostgreSQL 18 server with one database per service (`ff_identity_db`, `ff_knowledge_db`,
`ff_chat_db`, `ff_support_db`). Services talk by REST; every change is also written to an outbox table.
Models: Groq `openai/gpt-oss-20b` (light) and `openai/gpt-oss-120b` (heavy), optional local Ollama model as last
fallback; Ollama `nomic-embed-text` (768 dimensions) for embeddings. Memurai is the Redis cache.
Planned, not built: Audit service, RabbitMQ, MinIO, Nginx gateway, OpenTelemetry/Langfuse (see DESIGN.md section 13).

## Non-negotiable rules (from the design)

1. **No cross-service database access and no cross-service foreign keys.** Services refer to each other by id only.
2. **Every service verifies the JWT itself** (RS256, public key from Identity's JWKS; signature, exp, iss, aud).
3. **Access control is inside the Knowledge SQL query**, from the roles in the verified token (deny by default).
   Chat calls Knowledge with the employee's own token and never receives a chunk the user may not read.
4. **Evidence gate:** answer only from retrieved sources. Every answer cites `[S#]`; every number must appear in a cited
   source. If evidence is weak or validation fails, offer a finance support agent instead of guessing.
5. **Escalation is offer, then confirm.** The run ends with an offer; `POST /v1/chat/{request_id}/escalate` creates the
   handoff. Only Chat creates handoffs (shared `INTERNAL_SERVICE_KEY` plus the employee's token).
6. **Cache:** key from the sorted role keys, the prompt version and the rewritten question. Shared only by users with the
   same roles. Every hit is re-validated with Knowledge. Follow-up questions are not cached. At most 2000 answers per role
   group, 7 days unused then removed. Any cache problem is a miss, never an error.
7. **Summaries and memories are background, never evidence.** They are never cited.
8. **No secrets in logs.** Every log line passes the secret-masking filter. Logs hold ids, counts, timings and outcomes.
   Personal data in questions is masked before it is stored or sent to support.
9. **Every request has a `request_id`** (header `X-Request-ID`) that appears in logs and events and is passed to other services.
10. **Every change other services may need is written to `outbox_events` in the same transaction.**
11. **Nothing is deleted without a retention rule** (DESIGN.md section 10). Unsent outbox events are never deleted.
12. **Retries must be safe.** Creation uses `request_id` as a unique key, so a repeat returns the same result.
13. **Optional parts fail quietly** (cache, memory, citation re-check of a cached answer). They never crash a request.

## Conventions

- Python 3.13, FastAPI, Pydantic v2, SQLAlchemy 2 async with asyncpg, Alembic migrations per service (raw SQL).
- Each service: `services/<name>/app/` with `main.py`, `settings.py`, `db.py`, `models.py`, `api/`, `core/`
  (`auth.py`, `telemetry.py`, `wiring.py`), `events/publisher.py`, `jobs.py`; tests in `services/<name>/tests/`.
- The Chat pipeline is in `app/pipeline/graph.py`; every node is wrapped so its time and result are logged as `pipeline_step`.
- Swappable parts sit behind interfaces, chosen in `app/core/wiring.py`: answer cache (Noop or Redis), file storage
  (local folder by default, MinIO with `STORAGE_BACKEND=s3`), ingest queue (in-process, later RabbitMQ).
- The old HTML test pages (Chat `/demo`, Human Support `/agent`, Knowledge `/admin`) were removed on 19 Nov and
  replaced by the React app in `frontend/`. Services serve only APIs.
- Shared packages: `ff_auth` (JWT check, `UserPrincipal`, `require_role`), `ff_observability` (request id, JSON logs,
  `/health/live`, `/health/ready`, `/metrics`). `app/core/telemetry.py` adds secret masking and the `ff_*` metrics.
- Every model and embedding call records exact usage through `app/llm/usage.py` (chat) / `app/usage.py` (knowledge):
  only provider numbers, NULL when missing, never estimated. Prices: `LLM_PRICES_INR` (INR per 1M tokens).
- New metrics come from log events in `telemetry.py`, not from metric calls in business code. Do not reuse names that
  `ff_observability` owns (`ff_http_*`).
- Every threshold is a setting with the default given in the design.
- Tests: `pytest`. Database tests run against the real PostgreSQL inside a transaction that is rolled back
  (`tests/conftest.py`), never SQLite.

## Local development (Windows, VS Code, PowerShell)

- Project root: `C:\finance_support` (moved from OneDrive on 23 Nov; the shared packages were re-installed with
  `pip install -e` from the new path), virtual environment in `.venv`.
- Installed natively: PostgreSQL 18 + pgvector, Memurai, Ollama, Prometheus (`C:\financeflow\tools\prometheus`),
  Grafana. Groq API key only in `services\chat\.env`. JWT private key in `C:\Users\dhire\.financeflow\`.
- Docker (added 23 Nov, see README "Run with Docker" and DESIGN.md 12.1): `docker-compose.yml`, profiles `core`
  (default), `full` (monitoring, RabbitMQ, Redis/PostgreSQL exporters) and `storage` (MinIO, C1). Scripts: `docker_up.ps1 -Profile core|full`, `docker_down.ps1`, `docker_smoke.ps1`,
  `docker_seed.ps1`, `use_docker.ps1` / `use_native.ps1` (as Administrator; switch between the two setups).
  Native and Docker use the same ports, so only one runs at a time. Ollama stays on the host.
  Python images install `docker/requirements.lock.txt` (exact .venv versions); regenerate it after changing
  `requirements.txt`. Files that run in Linux keep LF endings (`.gitattributes`).
- Give full PowerShell commands that start from the project root, and say which folder they must run in
  (`python -m app...` and `alembic` run inside `services\<name>`).
- Start services only with `.\scripts\start_all.ps1` (a service started from the wrong folder runs the wrong app).
  Other scripts: `start_monitoring.ps1`, `ff.ps1`, `trace.ps1`, `run_retention.ps1`, `setup_human_support.ps1`.
- Data that should stay out of OneDrive (Prometheus data, cold storage) goes under `C:\financeflow\`.

## Build status

- [x] 0. Foundation: folders, venv, databases, shared packages, logs
- [x] 1. Identity (incl. user admin and housekeeping)
- [x] 2. Knowledge (incl. versions, access changes, retire and restore)
- [x] 3. Chat core (guardrails, intent, about_me, retrieval, evidence, generation, validation)
- [x] 4. Conversations (summaries, cross-chat memory, archive and cold storage)
- [x] 5. Cache and fallback LLM
- [x] 6. Human Support
- [x] Observability: masking, metrics, Prometheus alerts, Grafana dashboard
- [ ] 7. Audit
- [x] Docker: compose (core/full), Nginx gateway with the React app, MinIO adapter (default stays local folder)
- [ ] 8. RabbitMQ (events, ingestion worker), MinIO image choice, gateway rate limits and scaling, scheduler container
- [ ] 9. Hardening (evaluation set, thresholds, traces, load test, security review, separate DB user for Human Support)

- [x] Token usage: llm_usage (chat, knowledge), model-call middleware chain, cache savings, /admin/usage, Grafana row
- [x] P4.2: ProcureMate Grafana dashboards (provisioned), P2P read-only gauge collector, worker metrics, context builder

Tests today: Identity 89, Knowledge 47, Chat 516 (+1 opt-in live test), Human Support 6, P2P 556, ff_auth 10, ff_observability 11,
Docker files 73 (`docker\tests`), frontend 177.

## Open decisions (ask the owner, do not guess)

- Groq data terms for finance documents (document text is sent to Groq's hosted API).
- The local Ollama chat model for the last fallback (empty = no local fallback).
- When cold-stored chat files may be erased (a compliance decision).
- Where alerts are sent (rules exist; delivery is deferred).
- `MIN_SCORE` (0.60) and `MEMORY_MIN_SIMILARITY` (0.60) values, from an evaluation set.
- When to move from the demo setup (local folder, in-process ingestion, Chat reading support replies) to MinIO and RabbitMQ.
- Which S3 image to run in Docker: MinIO no longer publishes free images (`minio/minio`, `minio/mc` cannot be pulled);
  set `MINIO_IMAGE` / `MINIO_MC_IMAGE` in the root `.env` once chosen, then `docker_up.ps1 -Profile storage`
  (C1: minio and minio-init moved to the `storage` profile, so `-Profile full` works without them).

## Working rules (all batches)
- Read CLAUDE.md, DESIGN.md and docs/P2P_DESIGN.md before any change.
- Never change existing behaviour, APIs or design without asking first.
- Never put secrets in files you create (.env values, Groq key, JWT key, passwords).
  Use *.example files with placeholder values only.
- Every batch: first give a plan (files, tables, endpoints, tests) and wait for approval.
- Every batch ends with: all tests passing, a list of files created/changed,
  and manual test steps.
- Keep internal names (ff_ databases, ff_* metrics, ff_auth, ff_observability).

## P2P (from docs/P2P_DESIGN.md)
- New service services/p2p, port 8005, database ff_p2p_db; new p2p worker for timers.
- Hierarchy (reporting manager, reporting partner) lives ONLY in Identity;
  P2P reads it through the Identity API.
- Email: mail adapter with two modes, MAIL_MODE=simulator (local inbox page, default)
  and MAIL_MODE=graph (Microsoft Graph, later).
- Timers: P2P worker checks due timers every 5 minutes;
  TIME_SCALE setting (1 = real time; e.g. 1440 = one day becomes one minute for demos).
- Money decisions are always made by people; the bot never approves, selects or pays.
- Every P2P action writes an outbox event in the same transaction (for the audit trail).
- Ticket numbers: RT + 7 digits from a database sequence (RT0000001).
- Agents and tools (docs/P2P_DESIGN.md section 10): 2 AI agents (Request agent in the
  chat graph, Procurement agent in the P2P worker), 4 plain-code tools (Ticket, Mail,
  Check, Knowledge) and a rules-based Supervisor (state machine + timer worker).
- LangGraph only orders steps inside one agent run (one chat message, one document).
  It never holds a purchase across days; the Supervisor does.
- LangChain only inside AI steps: prompt templates, with_structured_output into
  Pydantic models, PDF loader, embeddings.
- ChatGroq / ChatOllama are called ONLY through the existing provider
  (chat app/llm/provider.py), so there is one fallback chain and one token log.
- The AI never chooses the next stage, approves, selects, matches or pays.
- Middleware: every model call goes through one chain in the provider
  (guard -> PII mask -> context builder -> retry/fallback -> model -> token log ->
  output checks). Agents never call a model directly.
- Infrastructure runs in Docker compose: nginx, postgres+pgvector, redis, rabbitmq,
  minio, prometheus, grafana, and all services. Ollama stays on the host.
- Context graph: every important decision writes a decision trace (decision_traces +
  trace_links in ff_p2p_db) in the same transaction as its outbox event. Past
  decisions are advice only. No Neo4j; plain PostgreSQL.
- docs/P2P_DESIGN.md is the source of truth. Map every rule you implement to its
  section, and end each plan with "Assumptions & open questions" instead of deciding
  things the design does not state.
- Done in P1.2: hierarchy in Identity (users.reporting_manager_id / reporting_partner_id),
  roles data_admin, procurement, partner; P2P reads it from
  GET /internal/users/{id}/hierarchy with X-Service-Key (DESIGN.md section 4).
- Done in P1.3a: P2P master data (migration p0002: projects, tasks, budgets, items, vendors,
  vendor_items, vendor_code_seq) in `app/masterdata/` (fields.py, service.py, csv_import.py);
  admin APIs /master/... (data_admin; vendors and vendor-items also procurement), CSV import
  (all or nothing), GET /my/projects (partner); Identity GET /internal/partners; P2P's
  `app/clients/identity.py` (fail closed: Identity down = 503, nothing saved). Every change
  writes p2p.master_data_changed (old/new, PAN/GSTIN/phone masked) to the outbox; no decision
  trace for master data. penalty_terms, finance_agents and company details come in P1.3c.
- Done in P1.3b: frontend `pages/DataAdmin.jsx` (tabs Projects with budget and tasks, Items,
  Vendors, Vendor-items; add/edit, status toggle, CSV upload with row errors; procurement sees
  only Vendors and Vendor-items), `pages/MyProjects.jsx` (partner), helpers in
  `lib/masterdata.js`, Data admin and Procurement login choices land on Data admin, 5th status
  dot (P2P). Backend: POST /master/vendors with no code and no GSTIN and a matching name gives
  409 possible_duplicate until `confirm_new: true`; that event carries confirmed_duplicate_of.
- Done in P1.3c: migration p0003 (penalty_terms: one company default with vendor_id NULL plus
  optional per-vendor overrides, both % of PO value, per-day <= maximum; finance_agents: Identity
  user id only, active/away, p2p_skill). Company details and the mailbox are rows 'company' and
  'mailbox' of the settings table (`app/masterdata/settings_data.py`). PO number format parts
  {YYYY} {YY} {MM} {FY} (April-March) {SEQ:n}; `fields.po_number()` builds the number (Phase 2).
  APIs /master/penalty-terms, /master/finance-agents (+ -candidates), /master/company,
  /master/mailbox (all data_admin). Identity GET /internal/finance-agents and is_finance_agent in
  the internal hierarchy answer; adding an agent or making one active again is checked there
  (fail closed). Frontend tabs Penalty terms, Finance agents, Company, Mailbox. docker_up.ps1
  stops when a services\*\.env.docker misses a key of its example (`scripts/env_keys.ps1`, names only).

- Done in P1.4 (backend only): migration p0004 (requisitions, requisition_lines, tickets,
  ticket_links, ticket_notes, ticket_status_history, proc_ticket_seq). Approver = the partner
  who OWNS the project (owner correction, 24 Nov), not the requester's reporting partner;
  self_approval = requester is the owner. Estimate = highest active vendor price x quantity
  plus the low-high range, prices exclude GST. Check tool `app/tools/check.py` (codes, owner
  still an active partner via Identity, budget), Ticket tool `app/tools/ticket.py` (raise,
  status history, work/customer notes, assignment by load at RT creation with an Identity role
  re-check, never to the requester; reassign), flow in `app/supervisor/purchase.py`.
  Chat-only APIs (X-Service-Key + employee token): GET /internal/items/search,
  POST /internal/requests/estimate, /{id}/codes, /{id}/confirm. Agents: GET /tickets,
  GET /tickets/{number}, POST /tickets/{number}/notes, /reassign (procurement: PT tickets,
  work notes only). GET /my/tickets (customer notes only). No vendor -> RT in
  awaiting_vendor_details + PT ticket (PT + 7 digits). Budget short -> requisition
  on_hold_budget, no ticket. Refusals that must be audited (p2p.check_failed,
  p2p.request_refused, p2p.request_on_hold_budget) are committed with PurchaseError(keep=True)
  through `commit_or_keep`. Customer notes are stored with email_status 'queued'; the mail
  batch sends them. Traces: estimate_shown, ticket_assigned, ticket_reassigned.

- Done in P1.5: Request agent in the Chat graph (DESIGN.md 6.7): intents purchase_request,
  ticket_status, my_projects; nodes purchase, p2p_status, p2p_projects (`app/pipeline/p2p_agent.py`);
  the one AI step `app/pipeline/p2p_extract.py` (ChatPromptTemplate + PydanticOutputParser around
  provider.complete(json_mode), one retry, owner decision 24 Nov); `app/clients/p2p.py` calls P2P
  directly on P2P_URL (token + X-Service-Key on /internal + X-Request-ID). The open step lives in
  messages.p2p_step (Chat migration c0005), never in LangGraph; replies carry `actions` buttons.
  P2P GET /tickets/agents (finance_support_agent; Identity down = 503) for the Reassign list.
  Frontend: `pages/MyRequests.jsx` (everyone), `pages/P2PTickets.jsx` (agents: all tickets, notes,
  reassign; procurement: PT tickets, work notes), helpers `lib/p2p.js`, chat reply buttons.
  Manual-test fixes: word search with simple singulars in /internal/items/search; delivery address
  change at any step before the ticket (intent change_address, PATCH /internal/requests/{id}/delivery,
  event p2p.request_updated without the address); the AI step gets the chat summary, last 6 messages
  and current slots as context. Second round: classify runs first on the ORIGINAL message (last 2
  turns as context) and contextualize only for finance questions; Hinglish dates/quantities in the
  prompt plus fallbacks in `app/pipeline/hinglish.py`; purchase facts never mean "other"; delivery-time
  side questions answered from P2P lead time; lead-time warning step confirm_date; button replies
  skip the model. D6: extraction fills fields only from the latest message; codes win over an
  address; same address = no-op. D7: GROQ_LIGHT_TIMEOUT_S (default 10 s) per light-tier Groq
  attempt, then fallback; heavy tier keeps GROQ_TIMEOUT_S (30 s). Bug E: confirm_date replies
  (button, readable date, later words, keep words with a negation guard, then extraction; never the
  same warning twice; codes kept and checked after the estimate); messages ordered by created_at then
  role (question saved with the request's arrival time); nginx sends index.html with no-cache.
  Round 2: F (a later/new date in need_codes or need_confirm reopens the date; new estimate under a
  new request id; codes kept and re-checked), G (status question at any open step: status answer +
  one line with the open question, dialog kept; intent "status" + code words), E2b ("N tk/tak",
  ordinals only with by/till/until/before or a month; "5th floor" is never a date).
  Not in P1.5: partner approve/reject and the Approvals tab (stage 5).

- Done in P1.6: partner approval (stage 5). Migration p0005: partner_approvals (one per ticket and round),
  reminders (generic timers, status due/done/cancelled) and email_messages. The simulator mail adapter writes rows
  in the caller's transaction (owner decision Q3, 25 Nov), so the "mail simulator moves to the DB" item is closed.
  `app/supervisor/approval.py`:
  - send_approval() is reusable (P1.7 passes amount= and amount_basis="final_quote"). confirm() calls it for
    vendor tickets in the same transaction. It sends one email (to the owner, the requester's manager in CC),
    adds reminders on day 1 and 2 and the expiry on day 3, a work note and p2p.approval_sent.
  - decide() handles approve / reject from the Approvals tab. Reject needs a reason, which reaches the requester
    as a customer note. Identity is re-checked at the click. Exception route (Q4): owner_not_partner or
    owner_changed gives a 409, a work note and a customer note (once), and p2p.approval_exception on every try.
    The timers keep running.
  - run_due() is the P2P worker step, with one day = 1 day / TIME_SCALE.
  - Events: approval_sent, approval_approved / approval_self_approved, approval_rejected (reason masked by
    `fields.mask_text`), approval_expired, approval_reminder_sent, approval_exception, email_sent (recipients
    by user id only), reminder_cancelled. Trace: partner_decision.
  Q1: no self-approval threshold. Q2: no finance tracking ticket yet (Phase 4); approved = in_progress.
  APIs: GET /approvals?state=pending|decided, POST /approvals/{number}/approve|reject (partner), and
  GET /mail/simulator/messages (finance agent, data admin, finance admin, auditor). The ticket view fills
  next_due_reminder. Settings: APPROVAL_WAIT_DAYS=3, APPROVAL_REMINDER_EVERY_DAYS=1, TIME_SCALE > 0.
  Metric: ff_p2p_approval_events_total{event}. Frontend: `pages/Approvals.jsx` (partner),
  `pages/MailSimulator.jsx`, and a "Next reminder" line in P2P tickets.
  Chat: a delivery-date question gets a verdict first. Three levels from the lead time (min, max) in
  `_lead_level` (owner decision, 25 Nov), with no model call:
  - before today+min: "too soon", then the warning with its buttons (the same rule as before);
  - before today+max: "might be tight", then the normal next step;
  - otherwise: "should work".
  hinglish.py reads more question forms ("mil skte", "mil jyga", "can I get it by", "arrive by") and weekday
  dates (no "sat"/"sun"). Weekday rule (25 Nov): "this/iss Friday" = the coming one (today counts),
  "next/agle Friday" = next calendar week. The extraction prompt gets the same dates from
  `hinglish.week_calendar()`, and a weekday phrase in the message overrides the model's date in `_fill_gaps`.

- Done in P1.7: items that are not in the catalogue (owner decisions 25 and 26 Nov; P2P_DESIGN.md section 4
  "When the item is not in the catalogue").
  - Migration p0006: requisition_lines.item_id may be NULL (item_name and specification go on the line);
    requisitions.source catalogue | non_catalogue; ticket statuses awaiting_procurement and
    awaiting_requester_confirmation; a sourcing table (one row per sourcing RT); new reminder kinds
    sourcing_check, confirm_reminder and confirm_expiry, plus reminders.sourcing_id.
  - `app/supervisor/sourcing.py`:
    - start_sourcing (POST /internal/requests/sourcing), then the usual /codes and /confirm. confirm() calls
      raise_sourcing_ticket: an RT in awaiting_procurement (no PT ticket), a finance agent by load, and an email
      to procurement.
    - Procurement actions on POST /tickets/{n}/sourcing/wait | not-available | vendor-found (procurement role).
      Vendor found needs an active master-data vendor; the catalogue item link is optional; nothing is written to
      vendor_items. Procurement may now write customer notes on sourcing RTs, and each procurement note is an
      update (procurement_noted).
    - The requester answers on POST /my/tickets/{n}/confirm-cost | cancel. confirm-cost re-checks codes, owner
      and budget against the final cost, then calls send_approval(amount_basis="final_quote"). cancel sends
      procurement a work note and an email, and cancels every open reminder.
    - Worker (approval.run_due dispatches by kind): a daily check emails procurement while no update came; a
      wait-until date pauses it; after 3 quiet days the finance agent is alerted once. The requester gets 3 days
      to confirm the cost: daily note, closed on day 3.
    - procurement_recipients() is the one place that picks the email recipients (Identity
      GET /internal/procurement-users today).
  - Views: _base outer-joins the item and the sourcing row; V.line_item() names an item with or without the
    catalogue; procurement sees PT tickets plus sourcing RTs (filter sourcing=true).
  - Settings: SOURCING_REMINDER_EVERY_DAYS=1, SOURCING_AGENT_AFTER_DAYS=3, COST_CONFIRM_WAIT_DAYS=3.
    Metric: ff_p2p_sourcing_events_total{event}.
  - Chat: steps offer_sourcing (Ask procurement / Describe again; only a button or a clear yes starts it),
    need_spec (no estimate, no verdict, no promised date; a reply the model cannot read becomes the
    specification) and confirm_cost (Send for approval / Cancel under a status answer; no model call). The
    extraction field `specification` is new.
  - Frontend: P2P tickets gets a Sourcing only filter and a sourcing panel; My requests gets the cost with
    Send for approval / Cancel.
  - Fix: the reject note now has a full stop after the reason (approval.sentence()).
  - Manual-test fixes:
    - Names, not ids: P2P sends assigned_agent_name (Identity, fail-soft); the frontend falls back to
      "Finance agent".
    - Staff label "Awaiting requester confirmation" (statusLabel(s, "staff")).
    - Sourcing panel: three actions on top ("Wait until..." / "Not available..." / "Vendor found..."), a
      customer note by default for procurement, and the hint under the note box.
    - offer_sourcing: a clear yes also counts with procurement/source words, or when the reply starts with a
      yes word and has no new item words; negations never count. A reply with only date, quantity, codes or
      address keeps the item and asks the short question again. Only different item words search again.
    - need_spec: codes and address are kept (_keep_slots, checked right after the draft exists, P2P's
      "Please give the project code..." line is dropped then). In a mixed message, the leftover text is the
      specification (_leftover_spec).

- Done in P2.1: RFQ out (stage 6 first part; owner decisions 27 Nov; P2P_DESIGN.md section 4 stage 6).
  - Migration p0007: rfqs (one per ticket and round, UNIQUE ticket_id+round, sent_at, due_at, vendors_mapped,
    vendors_asked, min_quotes) and rfq_vendors (one per RFQ and vendor: sent | replied | no_reply | declined |
    not_sent + reason). Reminder kinds rfq_vendor_reminder (18 h) and rfq_agent_check (24 h) with reminders.rfq_id,
    and email_messages.vendor_id.
  - `app/supervisor/rfq.py` send_rfqs(): approval.decide() calls it through _next_step() in the approve transaction
    for catalogue requests.
    - One fixed-template email per active mapped vendor, sent to its quote_email with the assigned agent in CC.
      The subject is "RFQ RT… / V…", so P2.2 can link replies.
    - The email asks for unit price excl. GST, GST %, total, delivery time, validity and payment terms, and shows
      only the delivery city.
    - Fewer than MIN_QUOTES vendors, or a vendor without a quote email (row not_sent, no_quote_email): work note
      plus an rfq_agent_alert email. No PT ticket. Zero vendors: no timers.
  - Sourcing RTs get no RFQ: a work note, p2p.rfq_not_needed, and the note "purchase order is raised next".
  - One customer note for approval and RFQ: "...is approved by X; we have asked vendors for quotes."
  - Mail tool: send(vendor=...) puts the vendor's quote email in To; p2p.email_sent carries vendor_code.
  - Delivery city: optional city on the company delivery addresses (Data admin > Company). rfq.delivery_city()
    matches req.delivery_location against "label: address"; no match gives "shared with the purchase order".
  - Worker (approval.run_due dispatches by kind), calendar hours / TIME_SCALE:
    - 18 h: vendors still sent get "quote due in 6 hours".
    - 24 h: if any vendor is still sent, the agent gets "these quotes arrived (n of m), go ahead?" plus a work note.
      Statuses stay sent.
  - Events: p2p.rfq_sent, p2p.rfq_vendor_reminder_sent, p2p.rfq_agent_check_sent, p2p.rfq_not_needed.
  - Settings: RFQ_QUOTE_HOURS=24, RFQ_VENDOR_REMINDER_HOURS=18, MIN_QUOTES=3.
    Metric: ff_p2p_rfq_events_total{event}.
  - Ticket detail has "rfq" (vendors, status, sent, due; no emails). Frontend: RfqPanel in P2P tickets (agents),
    the "waits for the PO" line on sourcing RTs, City input in Data admin > Company, and helpers in lib/p2p.js.

- Done in P2.2: vendor quotes, RFQ replies (owner decisions 27 Nov; P2P_DESIGN.md section 4 stage 6 "reading replies").
  - Migration p0008: inbound email_messages (direction 'in', status 'received', rfq_vendor_id, in_reply_to,
    received_by, flags), email_attachments (sha256, pages, masked text, stored), quotes (one per reply; is_current,
    superseded_by; status reading | complete | incomplete | declined | needs_review), quote_fields (value, source
    model | agent | default, check ok | needs_review | missing), rfqs.first_quote_noted_at, reminder kind quote_read
    with reminders.email_id.
  - Inbound: POST /mail/simulator/vendor-replies (finance agents and procurement; multipart reference, from_address,
    text, pdf). `app/mail/inbound.py`: reference match, sender rule (A5: company domain match; public domains in
    PUBLIC_MAIL_DOMAINS need the exact quote email), bank-details masking (A2: a PDF with bank details is not stored),
    PDF checks (5 MB, %PDF-, 20 pages, text only; scanned/encrypted -> needs review). Refusals: p2p.vendor_reply_refused.
  - Model: `app/agents/quote_reader.py` (small LangGraph prepare -> extract -> check; ChatPromptTemplate +
    PydanticOutputParser, one retry) calls Chat's POST /internal/llm/json through `app/clients/chat.py` (B1:
    X-Service-Key only, step allow-list p2p_quote_read = heavy tier, LLM_JSON_MAX_CHARS, JSON object only; the
    guard takes a larger max_chars only there). Guard block -> needs_review + instruction_text_found, no vendor email.
  - Checks: `check.check_quote()` (A4 evidence: a number must be in the vendor's text; positive; GST_ALLOWED_RATES
    0,5,18,40; total within 1% or Rs 500 whichever is lower; requested quantity; INR; validity default 15 days).
  - `app/supervisor/quotes.py`: receive_reply, run_one (worker; quote_read row FOR UPDATE SKIP LOCKED, done in the
    result's transaction; the API's background try uses the same row, B6; Chat down: 3 tries 5 minutes apart),
    ONE vendor email per reply (agent in CC; vendor_request()): missing fields, values that failed the evidence check
    as "please confirm" (check.unconfirmed_fields), and the bank-details request (BANK_REQUEST; alone if nothing
    else is asked; manual-test fixes 28 Nov), one "quotes are coming in" customer note, correct_field
    (reason, source agent), mark_complete. The 24 h agent check counts replied and names declined vendors.
  - APIs: POST /tickets/{n}/quotes/{id}/fields/{field}, /complete (agents), GET /tickets/{n}/attachments/{id}
    (attachment download, nosniff, our own file name). Storage: `app/filestore/object_store.py` (not "storage": the root .gitignore ignores storage/; local
    P2P_STORAGE_DIR, s3 bucket financeflow-p2p), Docker volume p2p_files. No decision trace for reading (B5).
  - Events: p2p.vendor_reply_received, vendor_reply_refused, quote_superseded, quote_read (per-field checks),
    quote_read_failed, quote_declined, quote_fields_requested, quote_field_corrected, quote_marked_complete.
    Metric ff_p2p_quote_events_total{event}.
  - Frontend: Mail simulator "Add a vendor reply" form (procurement now sees the page, form only), RFQ panel Quote
    column with fields, source, check, flags, Correct..., Download, Mark complete; helpers in lib/p2p.js.

- Done in P2.3: finalise the quote, stage 7 (owner decisions 28 Nov; P2P_DESIGN.md section 4 stage 7).
  - Migration p0009: selections (one per RFQ: recommendation, choice, amounts excl./incl. GST, approved amount,
    increase %, reason, traces, reapproval_id, quote_expires_at; status no_usable_quote | recommended |
    on_hold_budget | awaiting_reapproval | ready_for_po | closed), rfqs.closed_at, reminder kinds rfq_finalise_due
    (48 h, also inserted for RFQs that were open) and quote_validity.
  - `app/supervisor/finalise.py`: recommend (check.recommend: lowest amount EXCL. GST among usable quotes that can
    deliver by need-by, else lowest with the flag; ties delivery, validity, vendor code), maybe_recommend_early
    (every asked vendor complete or declined; called after a read and after Mark complete), go_ahead (from the 24 h
    check), on_48h (no_reply + recommend), finalise (assigned agent only; reason when not the recommendation;
    refused: not complete, superseded, expired), _advance (budget excl. GST -> on_hold_budget; 10% rule excl. GST,
    exactly 10% ok -> send_approval round 2 amount_basis final_quote with extra_lines; else ready_for_po),
    budget_recheck, reapproved / approval_closed (approval.py), run_one (quote_validity alert).
  - approval.py: _next_step(approval) after a round-2 approval -> ready_for_po, no RFQ; reject / expiry close the
    selection; Approvals tab "round2" details. rfq.py schedules rfq_finalise_due.
  - APIs: POST /tickets/{n}/rfq/go-ahead | finalise {quote_id, reason} | budget-recheck. Ticket detail rfq.selection,
    rfq.can_go_ahead. Events p2p.quote_recommended, no_usable_quote, vendor_no_reply, rfq_go_ahead, rfq_closed,
    quote_finalised, final_budget_short, final_budget_recheck, reapproval_needed, ready_for_po, selection_closed,
    quote_validity_expired. Traces quote_recommended, quote_finalised. Metric ff_p2p_finalise_events_total{event}.
    Settings RFQ_FINALISE_HOURS=48, REAPPROVAL_PCT=10.
  - Frontend: P2P tickets "Finalise" box (recommendation table, Finalise recommended / another with a reason, Go
    ahead, Check budget again), Approvals tab round-2 lines; helpers in lib/p2p.js.

- Done in P2.3a: fixes from the P2.3 manual test (owner decisions 28 Nov; no migration, no new API).
  - Finalise box: "Recommended, waiting for <assigned agent name>" for other agents (selectionLabel(status, who)).
    The RFQ panel's "Fewer than 3 vendors asked" line is hidden once the RFQ or the ticket is closed (showFewerVendors).
  - Increase %: check.increase_pct(..., round_up=needs) rounds UP when round 2 is needed (10.00125 -> 10.01); the
    rule (needs_reapproval) stays on exact values. One stored value feeds the Finalise box, Approvals tab and email.
    _advance() sets approved_amount / increase_pct before the budget check, so on hold shows "approved ₹...".
  - Round 2 wording: subject "Second approval needed: RT... - final price above the approved estimate"
    (approval_email(round_no=)), work notes "Second approval (round 2) given / rejected by <name>", requester
    reminder and expiry notes about "the final price" (no amounts).
  - All vendors declined (asked > 0, all declined): finalise._close_all_declined() closes the ticket and the RFQ in
    the same transaction, cancels every due reminder of the ticket, writes the work note, the customer note (no vendor
    names) and an FYI email rfq_all_declined (instead of rfq_no_usable_quote); events p2p.no_usable_quote
    (ticket_closed true), p2p.rfq_closed, p2p.ticket_status_changed; metric label all_declined. The selection keeps
    status no_usable_quote (the selections CHECK allows 'closed' only with a chosen quote; no migration).
  - Timers: on_48h() does nothing once any selection exists (no second no-usable email); approval_closed() (round-2
    reject / expiry) cancels every due reminder of the ticket (quote_validity included). Tests for the vendor
    reminder skipping replied/declined vendors, RFQ timers cancelled at finalise, go ahead after a reviewed quote is
    corrected and marked complete, and round-1 reject / expiry leaving no due reminder (no code change needed).
  - Frontend: a 409 or 404 on a ticket action reloads the ticket and shows the reason on top (shouldReload;
    P2PTickets `failed()`); 400/403/422 stay next to the form with the typed values.

- Done in P2.4: purchase order, stage 8 part 1 (owner decisions 28 Nov; P2P_DESIGN.md section 4 stage 8).
  - Migration p0010 (upgrade only): purchase_orders (one per ticket; copies of company, vendor, delivery address,
    penalty terms; PDF key and sha256), po_lines, po_counters (gapless counter per printed prefix); selections
    statuses po_on_hold (+ po_hold_reason) and po_raised; 'closed' allowed without a chosen quote, and the
    all-declined path now closes the selection with p2p.selection_closed (old rows unchanged).
  - `app/supervisor/purchase_order.py` raise_po(): called by finalise._ready() in the same transaction (finalise,
    round-2 approval, Check budget again). Holds (po_on_hold, work note + one agent email): quote_expired,
    vendor_inactive, no_quote_email, company_details_missing, penalty_terms_missing. Budget row locked, checked
    again, committed += amount excl. GST (short -> on_hold_budget). Number from `fields.po_prefix()` +
    po_counters (FOR UPDATE; with {FY} restarts on 1 April; PO date in IST). Deliver by = PO date + quoted delivery
    days (Q2), need-by printed as Requested by; penalty from the day after Deliver by + grace days (Q3), vendor
    override else default. PO total (unit x qty + GST) vs quote total > ₹1 -> work note only. Email kind po_sent to
    the vendor's quote email, agent in CC, PDF attached (MAIL.send(attachments=) writes email_attachments rows;
    p2p.email_sent carries attachment_sha256), reference "PO… / RT…" in the subject. Customer note "The purchase
    order for your request RT… has been raised; please wait for delivery." (after round 2 it is part of the
    approval note). quote_validity timer cancelled. Ticket stays in_progress (Q6). No decision trace.
  - retry() = POST /tickets/{n}/po/retry "Raise PO again" (assigned agent only, every check again, also for
    selections that were ready_for_po before P2.4). GET /tickets/{n}/po/pdf (finance agents, attachment, nosniff,
    no-store). Ticket detail "po" for finance agents only. Events p2p.po_raised, p2p.po_on_hold, p2p.po_retry.
    Metric ff_p2p_po_events_total{event}.
  - PDF: `app/documents/po_pdf.py` render_po_pdf(PoDocument) (owner decision Q1: no new library; small writer,
    Helvetica, "INR" instead of ₹, swap for fpdf2 later behind this one function).
  - Frontend: PO panel in P2P tickets (number, date, vendor, amounts, dates, penalty, Download PDF, Raise PO
    again); helpers in lib/p2p.js. My requests shows only the note.
  - Chat: fix A (project and task in the first message are checked right after the estimate, never asked again;
    P2P's "Please give the project code..." line is dropped whenever the codes are already known) and fix B
    (`hinglish.go_ahead()`: "send for approval", "bhej do", "send it", send typos only right before an approval
    word; unclear or negated words still ask; valid codes -> ticket raised in the same reply; invalid codes or
    budget hold -> "Nothing was sent for approval."; catalogue requests only).

- Done in P2.5: PO part 2 + open items (owner decisions 28 Nov; P2P_DESIGN.md stage 8 and "not in the catalogue").
  - Migration p0011 (upgrade only): po_replies; purchase_orders vendor_delivery_date / delivery_date_status
    (waiting|confirmed|later|needs_review) / date_confirmed_at / date_set_by; reminders.po_id + kinds
    po_vendor_reminder, po_agent_alert, po_reply_read, fresh_rfq; selections superseded / awaiting_approval +
    superseded_by; rfqs.purpose (quotes|fresh_quotes|sourcing); sourcing status quote_requested; inbound emails may be
    po_reply; inserts fresh_rfq timers for open quote_expired holds and PO timers (from now) for open POs.
  - Vendor's PO reply (`app/supervisor/po_replies.py`, `app/agents/po_date_reader.py`): Mail simulator reference
    "PO… / RT…" (`inbound.find_po_reference`), same sender / bank / PDF rules as quotes; Chat step p2p_po_date_read
    (light model, Q12); evidence `check.dates_in()` / `check_po_date()` (Q6: written calendar dates only, dd/mm,
    no year = next one after the PO date). On/before Deliver by -> confirmed; later -> stored, Deliver by unchanged,
    agent note + email; no/unclear date -> one vendor email (agent CC); injection -> needs_review. Agent
    POST /tickets/{n}/po/delivery-date {date, reason} (Q5, assigned agent). Requester note "Your order for RT… is
    expected by <date>; it may take up to <grace> more days. Thank you for your patience." (Q3; 0 grace days ->
    left out, Q4). PO timers 24 h vendor reminder / 48 h agent alert (Q2, hours / TIME_SCALE; settings
    PO_DATE_REMINDER_HOURS, PO_DATE_AGENT_HOURS), stopped by a date or a closed ticket.
  - Fresh RFQ (`app/supervisor/fresh_rfq.py`, Q7/Q9/Q13): raise_po() with an expired quote -> old selection
    superseded, RFQ round n+1 (mapped vendors; sourcing: the same vendor), agent note + email, requester note "We are
    getting fresh prices for RT…; you will get an update."; then finalise / budget / 10% against the approved amount.
    Old holds (e.g. RT0002540) via the p0011 timer.
  - Sourcing option A (Q1): Vendor found (needs a quote email) -> RFQ to that one vendor (purpose sourcing, min 1) ->
    quote read -> assigned agent finalises (no budget / 10% yet) -> `sourcing.quote_ready()` (selection
    awaiting_approval, requester confirms the QUOTED cost, 3 days) -> partner approves -> PO at once. Decline or no
    quote by 48 h -> `sourcing.back_to_procurement()` (Q14; note and email name the vendor). Old-flow approved
    tickets: RFQ on approval, or POST /tickets/{n}/sourcing/request-quote (assigned agent). `rfq.OrderedItem` /
    `ordered_item()` / `label()` let RFQ, quote and finalise code handle items that are not in the catalogue.
  - Fixes: 6a/6b were a tab running an old bundle -> reload bar (`components/UpdateBar.jsx`, `lib/version.js`,
    Vite writes dist/version.json) and `h4 .pill` keeps its case; 6c penalty "e.g." hints and empty boxes; 6d one
    ask after a wrong code (P2P's "Please check the ... code.").
  - Frontend: PO panel vendor's date + Set delivery date; RFQ panel "Request the vendor's quote"; Mail simulator
    accepts PO references and shows outgoing attachments; RFQ header shows the purpose.
  - Test fix: test_terms_agents counts only its own outbox events (the dev DB may hold committed ones).
  - docker_up.ps1 (owner decision 28 Nov): build -> stop p2p_worker and p2p -> `compose run --rm -T migrate`
    (exit code checked; on failure p2p stays stopped) -> `up -d --no-build`. An old worker never runs against new
    migrations again (it had cancelled the fresh_rfq timer of RT0002540). Test in docker\tests.

- Done in P2.5a: fixes from the P2.5 manual test (owner decisions 28 Nov; no migration, no new API, no data change).
  - Mail simulator: a saved PO reply names "PO… / RT…" (`savedReplyRef`; P2P already returned po_number).
  - PO panel: "Confirmed: <date> (set by the finance agent)" / "LATER than Deliver by: <date> (set by the finance
    agent)"; "Confirmed by the vendor" only for a date from the vendor's reply. latest_reply.reviewed (P2P
    `_latest_reply`: an agent stored a date after that reply) -> its flags in grey as "Reviewed: <flag text>"
    (`replyFlagLines`); a newer reply is red again.
  - Increase % in words everywhere: `check.change_text()` / `changeText()` ("1.25% below the approved amount",
    "10.01% above the approved amount", "same as the approved amount") in the Finalise box, Approvals tab and the
    round-2 email. The stored value and events stay signed numbers.
  - Vendor found text: "Asks the vendor for a formal quote (RFQ)." and the button "Ask the vendor for a quote".
  - Back to procurement: `views.returned()` (sourcing open with a vendor) -> no unit_price/total/lead time in any
    view; staff detail has previous_vendor_code/name and previous_outcome declined | no_quote (latest sourcing RFQ),
    shown as "open · previous vendor V… Name declined / sent no quote" (`sourcingSummary`). The requester sees
    "procurement is finding a vendor" (`requesterCostText`; also on new sourcing tickets). The row keeps the vendor
    and price as history; Vendor found again replaces them.

## P2P open items for later batches
- Reply language (owner decision 2 Dec): texts written by the P2P service itself (estimate, approver line, ticket
  raised, status lines it sends, P2P refusals) stay English, so a Hinglish purchase reply can be mixed. A later P2P
  batch adds a language field to the /internal APIs and Hinglish texts there.
- P4.2 follow-ups: exact per-day paid amounts (today: today / 7d / 30d gauges); delivery and deduction traces;
  trace outcomes (on time?) are never filled in yet; alert rules on the new metrics (worker heartbeat, overdue timers).
- P4.1 follow-ups: TDS rates per vendor (section 14; today the agent enters TDS as a deduction); real bank / ERP
  link (the bot never pays). (Done 29 Nov: an FT of a closed RT can be reassigned, see the P4.1 section.)
- Send to procurement when all vendors decline (today the ticket closes, owner decision 28 Nov, P2.3a).
- One PO per ticket (amendments are versions of it, C3); a second PO for the same ticket is not built.
- P2.3 follow-ups: round-2 rejection: allow the agent to pick another quote instead of closing the ticket (owner
  to decide later).
- Mail simulator: dismiss is for received emails with no ticket (C1); a "link to ticket" button is still open.
- Audit trail (C2): search a person by name or email (today a user id only; needs an Identity lookup); Chat,
  Identity and Human Support events are not in the search; the Audit service itself is still planned.
- P2.2 follow-ups: real inbound mail (Graph) reuses `inbound.find_reference()` on the subject; an agent button
  "ask the vendor again" for missing fields after the one automatic email; OCR for scanned PDFs; quote validity
  expiry (section 6 "Quote expires before PO") comes with the 48 h finalise batch.
- Real mail (Microsoft Graph), owner note 27 Nov:
  - Sending must not happen inside the business transaction.
  - Write the email row as queued in the same transaction, and let the worker send it after commit (outbox
    pattern), with retry and a sent/failed status.
  - The simulator can keep writing directly until then.
- RFQ follow-up (P2.1): vendors added after the RFQ are not asked automatically. ("Go ahead with fewer quotes" is
  done in P2.3.)
- Procurement team mailbox setting in Data admin > Mailbox: when set, procurement emails go there instead of to
  each procurement user (owner prefers this later). Only `sourcing.procurement_recipients()` changes.
- Approval exception (owner decision Q4, 25 Nov): pause timers and re-send to the new owner when the data admin
  fixes the project owner.
- Approval by a one-time signed link in the partner's email (section 12) is not built; the email points to the
  Approvals tab. Approve / reject in chat (section 11) is not built.
- Unsubmitted P2P draft requisitions (cancelled or superseded) need a cleanup or expiry rule later.
- Customer note emails (requester, manager in CC), the partner shortfall email and the finance
  support notice for on_hold_budget are recorded ('queued') but not sent yet. Mail is now database-backed
  (P1.6); a later batch sends the queued customer notes through the Mail tool.
- (Done in P1.6: the owner is re-checked through Identity at approval time; exception route as above.)
- (Done in P2.4: the PO counter restarts each financial year with {FY}; each PO stores a copy of its penalty
  terms and company details.)
- (Done in P1.4: assignment re-checks the finance_support_agent role through Identity and skips
  agents that fail.)
## U1: ProcureMate portal (frontend redesign, owner decisions 28 Nov)
- The app and bot are "ProcureMate" ("Your finance and purchase assistant") in the frontend only. Backend texts that
  still say FinanceFlow (not changed yet): PO PDF footer and metadata (`p2p/app/documents/po_pdf.py`), emails in
  `approval.py`, `finalise.py`, `rfq.py` (2), `sourcing.py`, Identity's internal 403 text. Internal names stay.
- Theme: saffron #F59E0B with dark text #1F2937, links/focus #B45309, white + #F9FAFB panels. `src/lib/theme.js`
  holds the colours; `tests/u1.test.js` checks every text pair is WCAG AA and that styles.css uses the same values.
- Layout: fixed TopBar (logo = Home, page title, global ticket search, AccountMenu with My profile / Sign out),
  Sidebar (sections Main / Work / Admin from `lib/nav.js navFor()`, which only groups `roles.js screensFor()`;
  collapse kept in localStorage through `lib/storage.js`; slide-in below 900px; status dots in the footer),
  Breadcrumbs. Hash URLs (`lib/router.js`, Q1: no nginx change): #/home, #/chat, #/my-requests/RT…,
  #/p2p-tickets/RT…, #/approvals/RT…, … A page the roles may not open goes to Home with a note.
- Home (`pages/Home.jsx`, default after every login, Q5): greeting, Ask ProcureMate, Raise a purchase request
  (#/chat?start=purchase fills the box, never sends), cards per role from existing lists (`lib/home.js`).
- `components/ActionButton.jsx` + `lib/busy.js singleFlight`: "Working...", aria-busy and a double-click guard on
  buttons that send a request; it calls the same handler with the same event (nothing sent changes).
- Ticket search (`lib/search.js`, `components/TicketSearch.jsx`) on P2P tickets, My requests, Approvals and the top
  bar; no search on Support desk (Q3, handoffs have no number). "Not found" and "not allowed" give the same text
  "No ticket RT… that you can open.". Global search: staff GET /tickets/{n}, partner /approvals?number= (pending,
  then decided), everyone /my/tickets?number=.
- P2P (Q2, Q4; no migration, read only, no outbox event): `views.normalise_number()` ("rt2534", "2534" ->
  RT0002534, "pt12" -> PT0000012); number= on GET /tickets (same scope; also finds closed tickets),
  GET /my/tickets (own only) and GET /approvals (own, within the state); not a number -> empty list, never an error.
  GET /tickets items carry `attention` (recommended, po_on_hold, quote_needs_review, po_date_needs_review) from
  `views.attention()` (3 batched queries; closed tickets none). Tests: `services/p2p/tests/test_ticket_search.py`.

## P3.1: Delivery and invoice, stage 9 (owner decisions 28 Nov; P2P_DESIGN.md section 4 stage 9)
- Not in P3.1: three-way match, exception (EX) and finance tracking (FT) tickets, returns, payment (P3.2, Phase 4).
- Migration p0012 (upgrade only, no data inserted):
  - invoices: one per saved invoice; status complete | needs_review; checks jsonb {field: {source, check, reason}};
    starts_confirmation = the first invoice of the PO. Partial UNIQUE (vendor_id, invoice_number_norm).
  - invoice_lines (per-value checks), delivery_confirmations (one per ticket; requester | agent with reason and work
    names), delivery_lines.
  - reminders.invoice_id; kinds invoice_read, delivery_reminder, delivery_agent_alert.
  - email_messages inbound check allows kind delivery_invoice.
- Inbound (`app/supervisor/invoices.py` receive_invoice):
  - Mail simulator form field `kind` = quote | po_reply | delivery_invoice; left out = from the reference, as before.
  - "PO… / RT…" links to the PO like a PO reply.
  - Q1, unknown or wrong reference: saved unlinked with a red flag (unknown_po_reference on the RT, or
    unknown_reference with no ticket), never attached to a guessed PO. This needs a known active vendor sender
    (`known_vendor`: exact address first, then domain); an unknown sender is refused.
  - The unmatched email goes once to the RT's assigned agent (plus a work note), else to every active P2P agent
    (`p2p_agents`). Event p2p.invoice_unmatched (no email address).
  - Q2, invoices only: the PDF is stored even with bank details (`invoices/<RT>/<email id>.pdf`), finance agents
    only. The text stays masked. `inbound.bank_change_requested()` sets the flag bank_change_requested (only flagged).
- Reader `app/agents/invoice_reader.py`: LangGraph prepare -> extract -> check. Heavy step p2p_invoice_read (Chat
  ALLOWED_STEPS), InvoiceFacts with lines, one retry. Injection -> needs_review, and the agent fills the fields.
- Checks `check.check_invoice()`:
  - evidence for model values (agent values skip only this rule);
  - GST 0/5/18/40; line sums and taxable + GST = grand, each within INVOICE_SUM_TOLERANCE_INR (₹1);
  - PO number = the linked PO;
  - Q6: invoice date not in the future and not before the PO date; GSTIN = master GSTIN (no master GSTIN: info flag
    vendor_gstin_not_on_record).
  - `payment_days()` (Q3: "30 days after invoice" = 30, Net 45, advance = 0, unclear -> needs review);
    `normalise_ref()`.
- Worker `invoices.run_one`:
  - the model call runs with only the reminder locked, then PO -> ticket locked;
  - duplicate (same vendor + normalised number) -> not saved, email flag duplicate_invoice, work note and agent
    email. The insert runs in a savepoint (`begin_nested`), so a race on the unique index takes the same path,
    never a 500;
  - a second, different invoice for the PO -> needs_review with second_invoice, an agent email, no reminders;
  - the first invoice -> `delivery.start()`.
  - Chat down: 3 tries (reminder.seq counts them), then read_failed.
- `app/supervisor/delivery.py`:
  - start(): PO date timers stopped; RT -> Pending; the customer note "The vendor has confirmed delivery; please
    confirm you received the item."; delivery_reminder on days 1-3 (the last one says the agent will contact them),
    delivery_agent_alert on day 4 (Q5). P2P days = 1 day / TIME_SCALE.
  - confirm(): only the ticket's own requester (others -> 404). record(): the assigned agent, with a reason, only
    while no answer exists ("recorded by <agent> on behalf of <requester>").
  - Answers received_ok (date, default today IST) | damaged | wrong_item | short_quantity (0 <= qty < ordered);
    the last three need a description.
  - Each answer: an acknowledging customer note, a work note; a problem answer also gives one agent email (Q7).
    The ticket stays Pending (P3.2 closes it).
- APIs:
  - GET /tickets/{n} "delivery" panel (finance agents only).
  - POST /tickets/{n}/invoices/{id}/fields/{field} and /invoices/{id}/lines/{line_no}/{field} (value + reason; the
    next line_no adds a line).
  - POST /tickets/{n}/invoices/{id}/reviewed (only when every check is ok).
  - GET /tickets/{n}/invoices/{id}/pdf (finance agents). The generic /attachments route also refuses invoice PDFs
    to non-agents.
  - POST /tickets/{n}/delivery/record.
  - POST /my/tickets/{n}/delivery. GET /my/tickets items carry `delivery` (no amounts, no vendor).
- Attention flags invoice_needs_review (needs_review, or unreviewed bank_change / GSTIN flags, or an unmatched
  email newer than the latest invoice) and delivery_unconfirmed (the day-4 alert went, no answer yet).
- Events: p2p.invoice_received, invoice_unmatched, invoice_read, invoice_read_failed, invoice_duplicate,
  invoice_field_corrected (GSTIN masked), invoice_reviewed, delivery_confirmation_requested, delivery_reminder_sent,
  delivery_agent_alerted, delivery_confirmed (quantities and condition; no description text).
- Metrics ff_p2p_invoice_events_total{event}, ff_p2p_delivery_events_total{event}.
- Settings (settings.py only, not in the examples): DELIVERY_REMINDER_EVERY_DAYS=1, DELIVERY_CONFIRM_WAIT_DAYS=3,
  INVOICE_SUM_TOLERANCE_INR=1.
- Frontend:
  - P2P tickets DeliveryPanel + InvoiceDetail: fields and lines with checks, flags red until reviewed, contains bank
    details in grey, due date, Download invoice, Correct…, Add line, Mark reviewed, Record confirmation….
  - `components/DeliveryAnswerForm.jsx` (shared). My requests DeliveryActions. Home "Please confirm delivery" card
    (`home.deliveryWaiting`).
  - Mail simulator Reply type and the "Not attached to a PO" pill. Helpers in lib/p2p.js;
    tests `frontend/tests/p3_1.test.js`.
- Tests: `services/p2p/tests/test_invoices.py`, `test_delivery.py`, `test_invoice_api.py` (helpers
  `invoice_data.py`), Chat `test_internal_llm.py::test_invoice_step_uses_the_heavy_model`.
- Open for later: a "link to ticket" button for unmatched invoice emails; partial invoices; real mail (Graph) must
  tell a delivery + invoice email from a PO date reply without the simulator's Reply type.
- P3.1 fixes after the manual test (28 Nov, no migration, no data change):
  1. `lib/p2p.js mailFlagText()`: the bank-details line mentions the PDF only when one was attached.
     Delivery_invoice PDFs are kept; quotes and PO replies keep A2 (tests for both). The saved-invoice answer
     carries has_pdf.
  2. vendor_gstin_not_on_record is an info flag (view `info_flags`, grey, no attention). A real GSTIN mismatch is a
     failed field check (red).
  3. `noteAuthor()`: notes by the ticket's requester show "Requester" (not "Agent") in P2P tickets.
  4. `finalise.shown_increase_pct()`: every view and email works the % out from the stored amounts and rounds UP
     when round 2 was needed. Rows saved before P2.3a (RT0002535 and 2 others store 10.00) now show 10.01; the
     stored increase_pct is unchanged. Owner decision 28 Nov: leave those 3 stored rows as they are; showing the %
     from the amounts is enough (no data fix).
  5. `docker\tests` env-keys test runs powershell.exe with `-ExecutionPolicy Bypass` (it failed from Git Bash,
     where Windows blocks .ps1 files; unrelated to docker_up).

## P3.2: Three-way match, FT and EX tickets, returns, stage 10 (owner decisions 28/29 Nov; P2P_DESIGN.md stage 10)
- Not in P3.2: payment, penalty, UTR, vendor rating, budget committed -> spent (Phase 4), context builder (P4.2).
- Migration p0013 (upgrade only):
  - ft_ticket_seq, ex_ticket_seq; tickets.ticket_type finance_tracking | exception; UNIQUE (requisition_id,
    ticket_type) became a partial unique index without 'exception'.
  - delivery_rounds (round 1 rows inserted for every first invoice); delivery_confirmations.round, UNIQUE
    (ticket_id, round).
  - invoices status superseded | set_aside (+ superseded_by, set_aside_*); the duplicate index skips ONLY superseded
    rows (owner change 1: a set-aside number is still a duplicate on any PO).
  - email_messages.dismissed_*; match_results (never deleted; UNIQUE invoice + confirmation + basis); exceptions
    (one per EX: kind mismatch | short | return, status open | resolved, one open per FT); reminder kind match_due.
- Tickets (`app/tools/ticket.py`, `app/tickets/numbers.py`): `raise_child()` (FT under RT, EX under FT, the parent's
  agent, in_progress, linked); load counts only RT tickets; reassigning the RT moves its open FT and EX (FT/EX are
  never reassigned alone). FT/EX: work notes only (customer note -> 422), not in My requests or procurement scope.
  `views.normalise_number()` and `lib/search.js ticketNumber()` accept FT/EX and a pasted link (last path part).
- Rule `check.three_way_match()` + `difference_text()`: lines mapped by line_no; qty, unit price excl. GST and GST
  exact; invoice qty = received qty; damaged / wrong item; grand total within MATCH_TOTAL_TOLERANCE_INR (₹1).
  basis received_qty after "Close undelivered quantity" (the expected qty is the qty received).
- `app/supervisor/match.py`:
  - maybe_run() is called with the PO row locked: invoice read, Mark reviewed, a correction that makes the invoice
    complete, the delivery answer, Set aside, Close undelivered. It waits while the invoice needs review or a second
    invoice is not set aside; a stored result for the same invoice + answer + basis is returned (idempotent).
  - Passed: RT closed ("Your order is delivered and matched; this request is now closed."), every due reminder of
    the RT cancelled, open EX resolved (match_passed), FT note "Ready for payment on <due>", agent email
    match_passed.
  - Failed: one EX (return > short > mismatch); a later failure updates the open EX and its kind (owner change 3;
    previous kind in note and p2p.exception_updated); fixed-template vendor email ex_<kind> (vendor To, agent CC,
    "PO… / RT…", no bank details); RT Pending; customer note per kind.
  - catch_up(): every worker tick (`app/worker.py`), open RTs whose latest answer was never matched. Needed because a
    docker_up during the build ran p0013 with a half-built worker, which cancelled the 4 match_due timers (29 Nov).
    At most MATCH_CATCH_UP_BATCH (50) per tick; PO -> ticket, both FOR UPDATE SKIP LOCKED (busy = next tick); a
    ticket that cannot be matched yet writes nothing (test_the_sweep_writes_nothing_while_the_match_cannot_run).
  - p0013 is applied (schema checked against the file, 29 Nov). Owner rule: never edit p0013 again; any further
    schema change is a new migration, and ask the owner first.
  - Views: match_view (RT: latest table PO / invoice / received with ok, earlier runs, waiting reason), exception_view
    (EX), finance_view (FT: match_passed, closed_by_agent_decision, ready_for_payment), attention exception_open /
    return_pending, requester_state (matched_closed | closed | vendor_correcting | short_waiting | return_replace).
- `app/supervisor/exceptions.py` (the RT's assigned agent only): resolve (EX + RT closed, all RT timers cancelled,
  FT note "Match not passed; closed by agent decision: <reason>. Ready for payment on <due>.", exception_resolved
  match_passed=false, trace exception_resolved; owner changes 2 and 4), email_vendor, record_return, delivered
  (replacement / rest -> new round), rest_coming, close_undelivered. start_round(): one round at a time.
- `invoices.run_one` with an open EX: same number on this PO + return (or short with rest_expected) -> invoice
  reused, flag replacement_delivery, new round; otherwise the corrected invoice supersedes the current one (savepoint)
  and the match runs (a return also starts a round). Same number on another PO is still a duplicate. set_aside(),
  dismiss_email(); superseded / set-aside invoices are records only (409 on corrections, never red).
- `delivery.py`: start(round_no=…) writes delivery_rounds; _confirmation() is the current round's answer;
  requester_views carries round and match_state; unconfirmed_after_alert per round.
- APIs: GET /tickets?type=finance_tracking|exception; detail "match" (RT), "exception" (EX), "finance" (FT), finance
  agents only; POST /tickets/{RT}/invoices/{id}/set-aside, /tickets/{RT}/emails/{id}/dismiss,
  /tickets/{EX}/exception/resolve | email-vendor | return | delivered | rest-coming | close-undelivered.
- Events: p2p.match_passed, match_failed, exception_raised, exception_updated, exception_resolved, return_recorded,
  invoice_superseded, invoice_reused, invoice_set_aside, invoice_email_dismissed, delivery_round_started,
  exception_vendor_emailed. Trace match_result. Metric ff_p2p_match_events_total{event}. Setting
  MATCH_TOTAL_TOLERANCE_INR=1 (settings.py only).
- Frontend: P2P tickets type filter RT/PT/FT/EX, MatchPanel (red rows), ExceptionPanel (actions with reasons),
  FinancePanel, Set aside… / Dismiss… (ReasonAction), earlier rounds; a returned sourcing ticket shows "Finalise ·
  previous round N · Closed"; My requests plain words + "What have you received now?" in round 2; Home labels
  exception_open / return_pending. Tests `frontend/tests/p3_2.test.js`.
- Tests: `services/p2p/tests/test_match_rules.py`, `test_match.py` (lock test + sequential one-result-one-EX test),
  `test_exceptions.py`, `test_match_api.py` (helpers `match_data.py`); P3.1 delivery tests now expect the match.
- Open for later: dismiss for unmatched emails without a ticket (Mail simulator); partial invoices; payment (Phase 4)
  reads FT finance_view.match_passed / closed_by_agent_decision.
- Display fixes after the manual test (29 Nov, no schema or data change):
  1. EX panel `exceptionDifferences()`: open = red "Differences (latest run, round N)"; resolved by the match =
     "Resolved: the match passed on <date>" + grey collapsed "Earlier runs" (exception_view.runs); closed by the
     agent = grey "Differences when closed".
  2. `check.difference_text(d, basis)`: with basis received_qty "Line 1 quantity: expected 1 (PO 2, 1 closed),
     invoice 2, received 1" and "Grand total (incl. GST): expected ₹… (for the quantity received), invoice ₹…" in the
     work note, the vendor email and the Match panel; table rows carry expected / closed (`matchValue`).
  3. Superseded / set-aside invoices: every flag grey (`invoiceFlagLines`), listed under a collapsed "Earlier
     invoices" (`splitInvoices`).
  4. Linked chips are links with plain labels from the other ticket's type (`linkLabel`: Request, Finance tracking,
     Exception, Procurement ticket); an EX detail also lists its RT (role grandparent). Tests `frontend/tests/p3_2b.test.js`.

## P4.1: Payment and close, stages 11 and 12 (owner decisions 29 Nov; P2P_DESIGN.md stages 11-12, sections 6, 7, 13)
- Not in P4.1: Grafana dashboards and the context builder (P4.2); real Outlook, bank or ERP (the bot never pays).
- Owner decisions:
  - D1: the penalty base is the invoice's taxable value (excl. GST). New POs print "of the invoiced value
    (excluding GST)" (`po_pdf.penalty_clause`); old PDFs are unchanged.
  - D2: vendor rating = 1 + 4 x (0.5 on-time share + 0.3 first-match-passed share + 0.2 (1 - min(1,
    exceptions / orders))), one decimal. On time = 0 penalty days. No rating before the first paid FT. Weights
    RATING_W_*.
  - D3: My projects shows no budget figures (the 24 Nov decision stays).
  - D4: a reversal marks the payment reversed (amounts never change), undoes the stored budget effect, reopens the
    FT, recomputes the rating and sets the timers again. Waivers and deductions can be withdrawn (with a reason,
    row kept) before the payment.
  - Plan-review changes:
    1. Overdue = the start of the day AFTER the due date (IST); paying on the due date is on time.
    2. amount_paid > the invoice grand total -> 422 (and a row CHECK).
    3. Deductions (TDS, credit note) do not change spent.
    4. An RT that closes without a PO cancels its open FT.
- Migration p0014 (upgrade only, no data):
  - payments: copies of the payable; request_id UNIQUE; status recorded | reversed; partial UNIQUE (ft_ticket_id)
    WHERE recorded; committed_released / spent_added; CHECKs on the UTR regex, amount <= gross and amount_differs.
  - payment_adjustments: penalty_waiver | deduction | reversal, active | withdrawn.
  - vendor_ratings: insert only.
  - reminder kinds payment_reminder and payment_overdue, on the FT ticket.
- FT at approval: `approval.decide()` calls `match.ensure_ft(opened_by="approval")`; the match keeps the fallback
  for older RTs (no backfill). `ticket.set_status()`: an RT closed/cancelled with no PO -> its open FT is cancelled
  (`_cancel_unpaid_ft`, log ft_cancelled).
- `check.py`: days_late(), penalty_amount() (min(rate x days, cap) % of taxable, to the rupee), payable() (net never
  below 0), utr_ok() (^[A-Za-z0-9]{6,30}$), vendor_rating().
- `app/supervisor/payments.py`:
  - context() / payable_for(): the current invoice; the received date of the round that closed the RT (latest
    passed match, else the latest round for an agent decision).
  - schedule(): called from match._passed, exceptions.resolve and the worker sweep catch_up(). It writes
    p2p.penalty_calculated and an FT work note and sets the 2 timers. No email: the P3.2 match_passed email is the
    "please pay" email.
  - run_one(): reminder and overdue emails plus work notes, once each.
  - waive / add_deduction / withdraw / record / reverse: the FT's assigned agent only, never the RT's requester.
    Lock order PO -> RT -> FT -> budget (-> vendor for the rating).
  - record(): in one transaction — payment row (savepoint; IntegrityError -> 409 already_paid), timers cancelled,
    budget committed -= po.amount_excl_gst (in full, floored at 0, flag committed_short), spent += taxable -
    penalty_deducted, FT closed with the full work note, RT finance-only work note, rating, events, trace.
  - panel() / due_list() / attention() (payment_overdue). payment_state waiting | ready | due_soon | overdue | paid
    | cancelled follows the timers (so TIME_SCALE moves it), counting only timers since the latest reversal.
- APIs:
  - POST /tickets/{FT}/payment/waive | deductions | adjustments/{id}/withdraw, POST /tickets/{FT}/payment,
    /payment/reverse.
  - GET /tickets?payments_due=true (agents; soonest due first).
  - The FT detail "finance" gains payable, adjustments, payment, earlier_payments, payment_state and actions.
  - The RFQ view's vendor rows carry vendor_rating.
- Events:
  - p2p.payment_recorded (amounts, UTR, agent, amount_differs, match_passed), penalty_calculated, penalty_waived,
    deduction_added, payment_adjustment_withdrawn, payment_reversed;
  - p2p.budget_spent (before / after, available), vendor_rating_changed, payment_reminder_sent,
    payment_overdue_sent.
  - Traces: penalty_waived, payment_recorded, payment_reversed.
  - Metric ff_p2p_payment_events_total{event}.
  - Settings (settings.py only): PAYMENT_REMINDER_DAYS_BEFORE=3, PAYMENT_CATCH_UP_BATCH=50,
    RATING_W_ON_TIME/FIRST_PASS/EXCEPTIONS.
- Frontend:
  - P2P tickets FinancePanel: payable table, red "Match not passed", pill, Waive penalty… / Add deduction… /
    Withdraw… / Record payment… / Reverse payment….
  - Type filter "Payments due"; the RFQ table shows the rating.
  - Home agent cards "Payments due in 3 days" and "Overdue payments".
  - Helpers in lib/p2p.js and lib/home.js; tests `frontend/tests/p4_1.test.js`.
- Tests: `services/p2p/tests/test_payment_rules.py`, `test_payments.py` (lock-order test + sequential one-payment
  test, two FTs on one project, closed undelivered qty), `test_payment_timers.py`, `test_payment_api.py` (helpers
  `payment_data.py`).
- Live data after docker_up (29 Nov): the four ready FTs (FT0000167/168/169/228, PRJ-101) have 0 penalty days. The
  worker set their timers: reminder at 00:00 IST 3 days before the due date, overdue at 00:00 IST the day after it.
- FT reassign (owner decision 29 Nov, after P4.1; no migration):
  - `T.reassign()` accepts an open FT whose RT is closed or cancelled. The rules are the same as for an RT: an
    active agent with the P2P skill, the Identity role re-check, never the requester, a reason, a work note,
    p2p.ticket_assigned and the trace ticket_reassigned.
  - The FT's open EX follows it ("Follows FT…: reassigned").
  - While the RT is open, an FT gets 422 follows_rt (it follows the RT). An EX alone gets not_assignable. A closed
    FT gets ticket_closed.
  - `T.reassignable()` feeds detail["reassignable"]; the frontend uses `canReassignTicket()` / `reassignHint()`.
  - The closed RT keeps its agent. The payment actions follow ft.assigned_agent_id, and the requester check still
    applies.
  - Tests: `services/p2p/tests/test_ft_reassign.py`; `test_exceptions.py` now expects follows_rt.
- Frontend fixes after the P4.1 manual test (29 Nov; no backend or schema change):
  - `lib/money.js parseMoney()`: money inputs accept Indian-format commas ("15,000", "1,67,000", "2,07,682.36").
    The commas are removed before the check and before sending. Anything else gets MONEY_HINT.
  - It is used by Record payment, Add deduction, Waive penalty and Data admin > Budget.
  - The Record payment amount follows the net payable until the agent types in it (`prefilledAmount`).
  - Tests: `frontend/tests/p4_1b.test.js`.

## P4.2: Grafana dashboards and the context builder (owner decisions 29 Nov; P2P_DESIGN.md sections 10, 11)
- No migration, no new library, no .env change, no LLM call, no prompt change.
- Owner decisions:
  1. New LLM counters; old metrics unchanged.
  2. Budgets labelled by project, capped at 50 (the rest "other").
  3. No agent label: assigned / unassigned only.
  4. Last paid price for finance agents only; the chat estimate is unchanged.
  5. Provisioning stays in `monitoring/grafana/`.
  6. docker_smoke reads no .env file.
  7. Exactly one collector process.
- Metrics (all from log events or the collector; names checked by `docker/tests/test_monitoring_files.py`):
  - Chat and Knowledge `telemetry.py` (still identical files):
    - `ff_llm_usage_cost_inr_total{service,step,model}` from the `llm_usage` line.
    - `ff_llm_fallbacks_total{tier,model}` and `ff_llm_all_failed_total{tier}` from new provider events
      `llm_fallback_used` and `llm_all_failed`.
    - `ff_llm_guard_blocks_total{step}` from `llm_input_blocked`, which now carries `step` (`usage.current_step()`);
      llm_json_blocked is not counted again.
    - `_USAGE_STEPS` starts purchase and p2p_* at 0.
  - P2P worker:
    - Serves its own /metrics (`start_metrics_server`, prometheus_client, P2P_WORKER_METRICS_HOST/PORT, default
      127.0.0.1:9105; Docker: 0.0.0.0 via compose environment, `expose` only, never published).
    - The tick log line sets `ff_p2p_worker_last_tick_timestamp_seconds` and `ff_p2p_worker_tick_seconds`. The API
      process exports that gauge at 0, so queries filter `job="p2p_worker"`.
    - Prometheus job `p2p_worker` in both prometheus files.
  - P2P collector (`app/core/collector.py`, read only):
    - Started in main.py lifespan (P2P_METRICS_COLLECTOR=true). It refreshes every P2P_METRICS_REFRESH_SECONDS=60 in a
      READ ONLY transaction into an in-memory snapshot; /metrics never queries.
    - Leader = holder of the session advisory lock LOCK_KEY on one dedicated connection. A standby exports nothing
      and retries every interval. Log `p2p_metrics_collector_started {mode, pid}`.
    - A failure keeps the old snapshot, sets `ff_p2p_collector_ok 0` and logs `p2p_metrics_refresh_failed`.
    - Gauges: ff_p2p_open_tickets{type,status,assigned}, reminders_overdue{kind} (P2P_METRICS_OVERDUE_GRACE_SECONDS
      600), quotes_needs_review, invoices_needs_review, po_on_hold{reason}, open_exceptions{kind},
      payments_due{state} (payments.state_of), amount_paid_inr{window today|7d|30d}, budget_inr{project,kind}
      (P2P_METRICS_MAX_PROJECTS 50), budget_projects, collector_ok, collector_last_success_timestamp_seconds.
    - Label names allow-list `LABEL_NAMES`. Unknown values never become labels.
- Grafana:
  - Provider `provisioning/dashboards/procuremate.yml`: folder ProcureMate, path /var/lib/grafana/procuremate-dashboards
    (separate from the FinanceFlow path, which is scanned recursively).
  - Four JSON files in `monitoring/grafana/dashboards/procuremate/`: service-health, llm-tokens-cost, p2p-operations,
    p2p-budgets. Saffron colours; per-day bars = increase over 24 h.
  - The panels use the `${datasource}` variable like the FinanceFlow dashboard. A fixed datasource uid failed on the
    existing grafana_data volume ("data source not found") and would need a datasource delete, so it was dropped.
  - Compose: GF_AUTH_ANONYMOUS_ENABLED false, GF_USERS_DEFAULT_THEME light, wget healthchecks for prometheus (/-/ready)
    and grafana (/api/health); grafana waits for prometheus healthy.
  - The FinanceFlow "Service up" panel includes p2p and p2p_worker.
  - docker_smoke section 6 (full profile only): Grafana /api/health database ok, every Prometheus target up.
  - The dashboards are checked by the owner after login.
- Context builder (`app/context/builder.py`, finance agents only, read only, no outbox event):
  - rating_inputs() is shared with `payments.rate_vendor`.
  - vendor_history() and mismatches(): failed matches in 6 months, the ticket's own excluded.
  - last_paid_prices(): PO line unit price of orders with a recorded payment; catalogue items only.
  - decision_history(): traces of the RT family (PT/FT/EX), max 50; names via Identity agents/partners/procurement,
    fail-soft; `what_text()` fixed sentences without UTR.
  - ticket_context() feeds GET /tickets/{n} "context" (RT) and "decisions" (RT, FT); procurement gets null.
- Frontend (P2P tickets):
  - Vendor history line under each Finalise candidate.
  - Grey past-mismatch warning in Delivery and invoice.
  - Last paid price under the estimate.
  - Collapsed "Decision history".
  - Helpers vendorHistoryText / mismatchWarning / lastPaidText / decisionLines; tests `frontend/tests/p4_2.test.js`.
- Tests:
  - P2P: `test_metrics_collector.py` (own lock key; differences against a first snapshot), `test_context_builder.py`,
    `test_context_api.py`.
  - Chat: `test_llm_metrics_p42.py`.
  - Docker: `docker/tests/test_monitoring_files.py`.
- docker_up -Profile full still fails on the MinIO image (open decision). P4.2 ran core, then `docker compose
  --profile full up -d --no-build prometheus grafana`.

## C0 + C1: usage and cost page, cleanup (owner decisions 29 Nov; DESIGN.md 6.6 and 12.1, P2P_DESIGN.md sections 4, 6)
- No migration, no new library. One new root `.env` key the owner adds: `MONITOR_DB_PASSWORD` (placeholder in
  `.env.example`).
- C0 usage and cost:
  - Chat and Knowledge `usage.py` (still identical apart from SERVICE): `fallbacks` in totals and groups (a success
    after a failed attempt in the same request and step; no request id = not counted), `earliest_day()` for
    `?all=true`, `missing_prices(chain)`.
  - `/admin/usage` (Chat, Knowledge): finance_admin, data_admin, auditor; Chat returns `price_missing` and
    `all_time`.
  - Chat startup logs `llm_price_missing {models}` (`main.warn_missing_prices`).
  - Frontend `pages/Usage.jsx` + `lib/usage.js` (screen `usage`, #/usage, finance admin and data admin):
    - periods Today, This month, Range, All time;
    - tables by service, step, model and day; P2P steps read "P2P (via Chat): …";
    - a red note for models with no price; CSV export built in the browser.
  - Guard test `services/chat/tests/test_usage_c0.py`: an AST scan of services/*/app for Groq/ChatGroq/ChatOllama
    names and Ollama /api/chat outside `app/llm/provider.py`.
  - Grafana LLM dashboard: "Exact totals: Usage & cost page".
- C1 cleanup:
  - User-facing "FinanceFlow" -> "ProcureMate":
    - PO PDF footer and Producer, emails (approval, finalise, rfq, sourcing), Identity's internal 403 text, script
      messages and window titles;
    - internal names, image names, the scheduled task name and the seed admin name stay;
    - `test_c1.py` checks P2P string constants.
  - Security: GET /tickets/{n} sets `rfq` to None for non-agents; procurement keeps `sourcing`. Tests `test_c1.py`.
  - Mail simulator:
    - GET /mail/simulator/messages?q= (subject ILIKE, escaped; or the ticket number via `normalise_number`);
    - POST /mail/simulator/messages/{id}/dismiss {reason} (finance agents; inbound emails with no ticket;
      `invoices.dismiss_unlinked`, event p2p.invoice_email_dismissed scope no_ticket, reason masked);
    - the view carries id, dismissed, dismiss_reason, can_dismiss;
    - frontend search box, Dismiss…, a grey "Dismissed" pill.
  - Stop fresh RFQ (`fresh_rfq.stop / extend / state`; closes open item Q8):
    - POST /tickets/{RT}/rfq/stop-fresh {reason, next extend_quote|close} and /rfq/extend-quote {valid_until,
      reason}, assigned agent only;
    - stop: the fresh RFQ is closed, its reminders cancelled, sent vendors set to no_reply, its selection closed;
    - extend_quote: the old selection goes back to po_on_hold/quote_expired and the vendor gets email
      quote_extension_request ("Quote extension RT… / V…");
    - extend: quote_expires_at = end of that day IST, then raise_po;
    - close: all timers cancelled, the ticket closed and a customer note with the masked reason;
    - events p2p.fresh_rfq_stopped, p2p.rfq_closed, p2p.quote_validity_extended;
    - detail["fresh_rfq"] {round, can_stop, awaiting_extension} (agents);
    - frontend FreshRfqPanel;
    - tests `test_fresh_rfq_stop.py`.
  - Decision history: `builder._money` -> "Rs 1,67,000" (check.inr), `_day` -> "29 Nov 2026".
  - Docker:
    - minio and minio-init in profile `storage`; docker_up `-Profile storage` = full + storage; docker_down stops
      all profiles.
    - Full profile: `pg-monitor-init` (user ff_monitor, pg_monitor only, password through psql \getenv),
      postgres-exporter v0.17.1 and redis_exporter v1.74.0 (expose only); Prometheus jobs postgres and redis.
    - Service health dashboard: real Redis/PostgreSQL panels. docker_smoke fails without the postgres and redis
      targets.
    - docker_up restarts prometheus after start (full/storage) because it reads its mounted config only at start.
      docker_smoke treats pg-monitor-init like migrate (one-off; exit 0 = ok).
- Line endings: the working copy is CRLF except the `eol=lf` files (compose, prometheus.docker.yml) and the
  Grafana JSONs (LF, checked by docker	ests).

## C2: auditor page (owner decisions 29 Nov, option A; P2P_DESIGN.md section 13)
- No migration, no new library, no index. P2P events only.
- `app/audit/search.py`:
  - Filters (ticket via `normalise_number` + `builder._family`, po, vendor, project, person, date_from, date_to,
    event_type) are combined with AND.
  - `masked()` masks again on output: keys with email, address, phone, mobile, account or ifsc -> "[hidden]"; pan
    and gstin -> mask_id; other strings -> mask_text plus 9-18-digit runs.
  - `search()` (before_id cursor, PAGE_SIZE 100, MAX_PAGE 200); `csv_text()` (CSV_LIMIT 10,000).
  - `safe_cell()` puts an apostrophe before =, +, -, @, tab or CR.
- `app/api/audit.py`:
  - GET /audit/events (+ names of the user ids, `people_names`, fail-soft) and GET /audit/events.csv
    (attachment, no-store, nosniff);
  - `auth.require_role("auditor")` only;
  - log `audit_search {filters (names), rows, export}`; no writes, no outbox event.
- Rule in the design: no P2P outbox purge before the Audit service exists.
- Frontend: `pages/Audit.jsx` + `lib/audit.js` (screen `audit`, #/audit, Admin section, auditor only): filters,
  table, a row expands to the masked payload, Load more, Export CSV. No edit buttons.
- Tests: `services/p2p/tests/test_audit.py` (roles, filters, family and project, masking, paging, names, CSV
  formula and limit, no writes, log names only), `frontend/tests/c2.test.js`. The two owner checks after C1 are in
  `test_c1.py` (procurement detail) and `test_fresh_rfq_stop.py` (a reply after the stop -> 409 closed_reference).

## C3: PO versions (owner decisions 29 Nov; P2P_DESIGN.md section 4 stage 8 "PO amendments")
- Migration p0015 (upgrade only, no data): `po_versions` (UNIQUE po_id+revision, request_id UNIQUE, snapshot,
  changes, reason masked, PDF key/sha/size, email_id, amended_by; Rev 0 has no reason) and
  `purchase_orders.revision` (0 = never amended). Applied through docker_up.
- `app/supervisor/po_amend.py`:
  - amend(): assigned agent; Deliver by, quantity down (stored as 3 decimals) and delivery address; reason;
    lock order PO -> RT -> budget.
  - can_amend() is false for a closed ticket, a PO that is not sent, any invoice, or any delivery round or answer
    ("Delivery is already recorded.").
  - The PO row and po_lines are updated in place; Rev 0 is saved at the first amendment.
  - Committed goes down by the difference; only a Deliver by change resets the vendor date status and the PO
    timers.
  - Email po_amended (subject "PO… / RT… (amended, Rev n)"), customer note without the address, trace po_amended,
    event p2p.po_amended (field names only for the address).
  - versions() and version_pdf() feed the panel and the downloads.
- PDF: PoDocument.revision / amendment_note / shown_number / date_amended; Rev 0 renders as before.
- API: POST /tickets/{RT}/po/amend (AmendBody; price/GST/vendor/item fields -> 422 not_amendable), GET
  /tickets/{RT}/po/pdf?revision=n. po_view adds revision, shown_number, quantity, unit, delivery_address, can_amend,
  why_not_amend, versions.
- Stored copies of the PO amount or quantity (owner addition 2), checked:
  - Only budgets.committed holds its own copy; the amend updates it in the same transaction.
  - These read purchase_orders / po_lines: match (po_lines), the delivery lines (made from po_lines at the first
    invoice, after which amending is blocked), payments (payable and committed release from po.amount_excl_gst),
    the FT finance view, the context builder (last paid price from po_lines).
  - History left unchanged (owner answer 4): requisition lines, selection amounts, partner_approvals.amount.
- Frontend: PO panel Rev pill, Amend PO… form (AmendPo), why-not line, "Earlier versions" with Download; helpers
  amendBody, amendProblem, canAmendPo, poVersionFileName, versionChangeText; tests `frontend/tests/c3.test.js`.
- Tests: `services/p2p/tests/test_po_amend.py` (11; incl. match and payment after a quantity change, the lock-order
  test that rolls back, the sequential two-version test, retry, the API).

## C4: context into the AI (owner decisions 29 Nov; P2P_DESIGN.md section 10)
- Chat `app/llm/provider.py`:
  - middleware step 2b `_add_context()`: JSON, input guard, PII mask of every string,
    `LLM_CONTEXT_MAX_CHARS`=3000 (`ContextTooLarge`), one user message `<facts>…</facts>`;
  - `complete(context=)`.
- Chat `/internal/llm/json`:
  - optional `context`, only for `CONTEXT_STEPS` = {p2p_quote_explain}; otherwise 422 context_not_allowed;
    too large -> 413 context_too_large;
  - new allow-listed step `p2p_quote_explain` (light).
- P2P migration p0016 (upgrade only, no data): `selections.explanation jsonb`. Applied through docker_up.
- P2P `app/agents/quote_explainer.py`:
  - facts() is read only and leaves out email, address, bank, PAN, GSTIN and phone; the free-text fields go through
    the audit masker; at most 2800 characters.
  - The AI step is a ChatPromptTemplate + PydanticOutputParser, light model, max_tokens 300, one retry.
  - check_text(): numbers (Indian format), dates (ISO, d/m/Y, "20 Dec 2026", "Dec 20, 2026") and percentages
    must be in the facts; 1-3 sentences (abbreviations like excl. are ignored), at most 450 characters, the
    recommended vendor code, no email or URL. Otherwise the plain text, with the reason.
  - explain(): any finance agent; stored per recommended_quote_id; the model is called with no row lock, then a
    short lock checks the recommendation did not change; event p2p.quote_explained (no text).
  - Chat down: plain text, not stored, a 60 s cool-down per process (no call).
- API POST /tickets/{RT}/rfq/explain (agent_only; get_chat dependency). rfq.selection.explanation in the detail.
- Frontend: ExplainRecommendation in the Finalise box, `explanationLabel()`; tests `frontend/tests/c4.test.js`.
- Fix found while building (Part 2 audit masker): ISO dates and timestamps were masked as phone numbers in the audit
  payloads; `audit.search.mask_value` now leaves them as they are (test_dates_are_not_mistaken_for_phone_numbers).
- Tests: Chat `test_context_c4.py` (context only for the allow-listed step; reader steps refused and still send none;
  size cap; injection in the facts blocked; PII masked); P2P `test_quote_explain.py` (facts content, check, stored
  once, plain fallbacks, Chat down, stale recommendation, API roles, readers send no context). `C4_PRINT_FACTS=1
  pytest -s -k personal tests/test_quote_explain.py` prints the facts the model gets.

## P5: Pipeline monitor (demo only; owner decisions 2 Dec; DESIGN.md section 11 "Pipeline monitor")
- No migration, no new library, no .env read or change. Off unless the owner sets `PIPELINE_VIEW_ENABLED=true` in the
  root `.env` (compose `x-common-env` passes it, default false; placeholder in `.env.example`).
- Shared publisher `packages/ff_observability/ff_observability/pipeline_events.py` (tests in
  `packages/ff_observability/tests`): `start/stop` in the lifespans of Chat, Knowledge and the P2P API (not the worker:
  only the API explains). Channel `ff:pipeline:events`, bounded queue, one sender task, allow-listed detail keys,
  `capture()` for tests. run_id = the request id.
- Chat: `app/pipeline/monitor.py` (step_detail, note, exact tokens from the request's llm_usage rows, graph_shape,
  for_viewer), `_timed` in graph.py sends chat events (and rag evidence_check / output_validate); generate sends
  answer_prompt and groq_generate; `app/api/pipeline.py` GET /admin/pipeline/graph and /stream (404 when off, before
  the token; roles finance_admin, data_admin, finance_support_agent; 429 over PIPELINE_STREAM_MAX=5; 503 Redis down;
  heartbeat; ends at token expiry). Settings pipeline_view_enabled, pipeline_stream_max, pipeline_stream_heartbeat_s.
- Knowledge `search_service.py` (owner decision 1, option b): the embedding and the keyword SQL run together; vector
  SQL after the embedding; similarity of keyword-only chunks read afterwards. `tests/test_search_parallel.py` keeps the
  pre-P5 search as a copy and proves identical results, ranks and tie order; one query at a time on the session; an
  embedding failure raises the same error even when the keyword SQL fails. RAG events: question (length only),
  embed_query, keyword_search, vector_search, rrf_fusion (title, section, ranks, cosine, RRF, access roles; the
  access query runs only when on, inside a savepoint). Settings pipeline_view_enabled, redis_url (compose REDIS_URL).
- P2P: `app/context/monitor.py` context_graph() (RT family and trace_links codes, decision kinds; savepoint, only when
  on) and quote_explainer events (paid_orders, mismatches_6m, vendor_history, facts_json with the masked facts,
  mask_and_cap, explain_prompt, light_model, output_parser, check_text, save_once or cached, run_end). Settings
  pipeline_view_enabled, redis_url (compose REDIS_URL).
- Viewer rules (owner decisions 2 and 3): "Document (no access)" when the viewer has none of the document's roles;
  facts values only for finance_admin and finance_support_agent (data_admin: keys with "•••" and the size).
- Frontend: screen `pipeline` (#/pipeline, Admin section, icon flow), `pages/PipelineMonitor.jsx`,
  `components/pipeline/GraphView.jsx` and `Timeline.jsx`, `lib/pipeline.js` (layouts with the mock's chat positions,
  planGroups, fromNodes, stats, texts), `.pm-*` styles. `call()` takes `signal`. Node type strips follow the code, not
  the mock: classify, contextualize and generate are "AI model" (plain message lists); purchase, explain_prompt and
  output_parser are "AI + LangChain"; answer_prompt is plain code. Tests `frontend/tests/p5.test.js`.
- Design reference: `C:\pm_design\pipeline_monitor_mock.html` (read only, outside the repo).

## P5b: purchase dialog, waiting and the same order again (owner decisions 2 Dec; DESIGN.md 6.7)
- Live-test bug: "let me check with partner" asked for the codes again; "same order again" and "jo upr ... vhi h"
  asked item, quantity and date from zero.
- Chat migration c0006 (upgrade only): partial index `idx_messages_user_p2p` (user_id, created_at DESC) WHERE
  jsonb_typeof(p2p_step) = 'object' (a saved "no step" is SQL NULL or JSON null; both are skipped).
- `memory.P2PDrafts` (lazy, created per request in `api/chat.py _drafts`, passed through the graph state
  `p2p_drafts`; only the purchase node reads it): `earlier()` = `pick_reusable()` over this user's steps of the
  last P2P_DRAFT_REUSE_DAYS=7 days (newest state per request; raised and reused requests are done);
  `reused_elsewhere(request_id)` for the double-order rule.
- `p2p_agent.py`: `_kept` (intent wait / `hinglish.waits_for_someone`, need_codes and need_confirm, no facts),
  `_offer_earlier` / `_at_offer_earlier` / `_use_earlier` (step offer_earlier; new request id + reused_from; date
  rules again; new estimate; codes never copied), steps `started_elsewhere` and the [Start a new one] button; the raised
  step carries reused_from. `p2p_extract.py`: intents wait and reuse, the earlier request as the provider's
  context block (`earlier_context`, retried without it if the guard refuses it). Texts in `app/pipeline/p2p_texts.py`.
- `prompts.py` INTENT_SYSTEM example "same order again" = purchase_request; PROMPT_VERSION answer-v3.
- Tests `services/chat/tests/test_purchase_reuse.py` (the 6-message conversation in English and Hinglish, with the
  model and with the code fallbacks only; old chat cannot raise after reuse; window, other user, raised, expired and
  too-soon dates, merging, no draft read for a policy question; DB tests rolled back, incl. EXPLAIN on the c0006
  index created inside the test transaction). `test_purchase_round2.py`: "I'll share the codes later" now gets the
  kept reply.
- Apply c0006 with docker_up (migrate) or `python -m alembic upgrade head` in `services\chat`.

## L1: reply language, finance topics, digits and no totals (owner decisions 2 Dec; DESIGN.md 6.1, 6.2)
- No migration, no new library. PROMPT_VERSION answer-v4.
- `classify` returns language en | hinglish (texts.norm; missing = en) in the same call; graph state `language`.
  In an open purchase step PurchaseFacts.language (same extraction call); the saved step keeps `lang` for button
  replies. `contextualize` also runs on a first Hinglish message (English search question).
- `app/texts.py`: every fixed reply Chat writes, en (exactly the old texts) and hinglish (Roman script, same
  placeholders): chat.<STATUS>, esc.*, p.* (purchase dialog, status and projects lists), STATUS_WORDS, LABELS (button
  labels only; reply texts stay English). say(key), using(lang) / use(lang) (ContextVar of the message being
  answered), join() ("and" / "aur"), label(). `p2p_texts.py` keeps only USE_EARLIER, START_NEW, day_text,
  short_address, draft_line. `escalation.message(reason, language)`; `api/chat.py` uses the result's language.
- Prompts: INTENT_SYSTEM finance topics + examples + tie-break ("If unsure ... choose finance_question") + language;
  REWRITE_SYSTEM "Write the question in English"; ANSWER_SYSTEM digits, counts in digits, no totals / no numbers from
  the question, `{language_rule}` via `answer_system(language)`.
- `validate.py` NUMBER_IN_WORDS (whole words, any case: hazaar/hazar/hajar/hajaar, lakh(s), lac(s), crore(s), sau,
  thousand(s), hundred(s), million(s); allowed when the cited source has the same word); check `numbers_in_digits`
  in the monitor and the Pipeline monitor page.
- Cache key: `cache_key(scope, version, question, language=...)`.
- Tests `services/chat/tests/test_language.py`; opt-in `tests/test_classify_live.py` (CHAT_LIVE_LLM=1, prints only
  the labels and one language).

## L2: purchases are goods and repairs only; language fallback (owner decisions 2 Dec; DESIGN.md 6.1)
- PROMPT_VERSION answer-v5. No migration, no new library, no extra model call.
- Live-test fix (3 Dec, PROMPT_VERSION answer-v6, prompt only): paying for / booking / reimbursing travel, hotel, cab or
  food for someone else or for personal use is finance_question, never out_of_scope (examples "kya main apni wife ka
  hotel bill claim kar sakta hoon", "can I book my brother's flight through the company"); out_of_scope only for
  topics with no company money (sports, weather, movies, news, coding, general knowledge).
- INTENT_SYSTEM: purchase_request = goods or a repair/maintenance service for work; NEVER tickets, hotel, cab, car,
  food, or anything for a friend, family or personal use (finance_question; counter-examples differ from the live
  test sentences). ANSWER_SYSTEM: a booking or ordering request first gets "cannot book or order" in one sentence.
- Extraction intent `change_topic` (+ item rule). `p2p_agent._not_a_purchase()`: change_topic, or
  `hinglish.not_a_purchase(item)`, or the whole message at ITEM_STEPS (None, need_details, choose_item,
  offer_sourcing, need_spec); never for cancel / status. "ticket" counts only with a travel word, or with a city
  (CITIES) when no own-ticket word is there (OWN_TICKET_WORDS: raise, number, status, approval, RT number).
  Returns p2p_left; graph `_after_purchase`: classify when it has not run yet, else contextualize with intent
  finance_question (edge purchase -> contextualize).
- `hinglish.looks_hinglish()` (HINGLISH_WORDS, 2+ words): en -> hinglish in classify (also when the model fails) and in
  the extraction; input_guard sets the language of a blocked message the same way.
- `texts.py` p.range ("5 to 7" / "5 se 7"). Tests `services/chat/tests/test_purchase_scope.py`; Hinglish openers in the
  older purchase tests now expect Hinglish replies (test_purchase_hinglish, test_purchase_delivery_verdict, the
  Hinglish reuse conversation, the go-ahead "bhej do na" case, the Hinglish status list); the sourcing tests use English
  openers. Frontend p5 test: the real edge list has purchase -> contextualize (0 crossings). `test_pipeline_monitor.py` and `test_guards_and_validation.py` updated for the 4th check and the
  cache key.

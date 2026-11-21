# Design checklist: does the running project match the design?

How to use: for each row, do the "Check" and tick the box only if it passes. Do not tick from memory; run it.
"§" is the section of `docs/DESIGN.md`. Run commands from the project root in PowerShell unless a folder is named.
For commands that need a token: `. .\scripts\ff.ps1` then `$t = Get-FFToken "<email>"` and use
`-Headers @{Authorization="Bearer $t"}`. Never print or paste the token.
There are no web pages in the backend. "Ask" below means:
`irm -Method Post http://127.0.0.1:8003/v1/chat -Headers (FF-Auth $t) -ContentType application/json -Body (@{message="<question>"; conversation_id=$c} | ConvertTo-Json)`
(leave out `conversation_id` for a new chat). The same calls can be tried at `http://127.0.0.1:<port>/docs`.

## Quick check: all tests (run first)

- [ ] T1 Every service's tests pass. Check, in each of `services\identity`, `knowledge`, `chat`, `human_support`:
  `..\..\.venv\Scripts\python -m pytest -q` → Identity 59, Knowledge 19, Chat 39, Human Support 6 passed.

## Foundation (§2, §3)

- [ ] F1 One PostgreSQL server, one database per service (`ff_identity_db`, `ff_knowledge_db`, `ff_chat_db`, `ff_support_db`). Check: pgAdmin.
- [ ] F2 pgvector is enabled in the knowledge and chat databases. Check: `SELECT extversion FROM pg_extension WHERE extname='vector';` in each.
- [ ] F3 No foreign key points to another service's table. Check: read `services\*\migrations\versions\*.py`; every `REFERENCES` is to a table of the same service.
- [ ] F4 The right service is on each port. Check: `8001,8002,8003,8004 | % { "$_ -> " + (irm "http://localhost:$_/openapi.json").info.title }` → identity, knowledge, chat, human_support.
- [ ] F5 Every service answers `/health/live`, `/health/ready` and `/metrics`. Check: `irm http://localhost:8003/health/ready` (and the other ports).
- [ ] F6 One `request_id` follows a question through Chat and Knowledge. Check: ask a question, then `.\scripts\trace.ps1 <request_id from the reply>`.
- [ ] F7 Settings come from `.env` files; no secret is in code. Check: `Select-String -Path services\*\app\*.py -Pattern "gsk_|password\s*=\s*\""` finds nothing.

## Identity (§4)

- [ ] I1 Login gives a 15-minute RS256 access token with `kid`, `iss`, `aud`, `sub`, `email`, `department`, `roles`, and a refresh token. Check: `tests` in `services\identity`, or decode the token's claims.
- [ ] I2 JWKS is published. Check: `irm http://localhost:8001/.well-known/jwks.json` shows a key with `kid` and no `key_ops`.
- [ ] I3 A refresh token works once; using it again revokes the family. Check: identity tests.
- [ ] I4 Passwords are stored as argon2id. Check: pgAdmin, `users.password_hash` starts with `$argon2id$`.
- [ ] I5 5 wrong passwords lock the account for 15 minutes, with the same 401 as a wrong password. Check: identity tests.
- [ ] I6 Only finance_admin can use `/admin/users`; an admin cannot disable themselves or remove their own finance_admin; disabling revokes refresh tokens. Check: `tests\test_admin.py`, `tests\test_admin_api.py`.
- [ ] I7 Old refresh tokens and sent outbox rows are cleaned up. Check: `tests\test_jobs.py`; `python -m app.jobs housekeeping` in `services\identity`.

## Knowledge (§5)

- [ ] K1 An uploaded PDF/DOCX/MD/TXT is split into chunks with 768-dimension embeddings. Check: upload one; pgAdmin `SELECT count(*), vector_dims(embedding) FROM document_chunks GROUP BY 2;`.
- [ ] K2 Search returns chunks with document title, version, section or page. Check: ask a known fact; the reply's `citations` show them.
- [ ] K3 Access is filtered inside SQL: a user without the document's role gets no chunks. Check: `tests\test_api_access.py`; or ask the same question as two users with different roles.
- [ ] K4 A new version replaces the old one (old chunks removed); an identical file gives 409. Check: `tests\test_document_admin_api.py`; upload the same file twice.
- [ ] K5 Retire, restore and access change work, and `/citations/validate` fails for a retired document or removed access. Check: knowledge tests; retire a document, ask the cached question again (it is answered fresh, not from cache).
- [ ] K6 A file without text is marked `failed` and an older version keeps serving. Check: `tests\test_ingestion.py`.

## Chat pipeline (§6.1)

- [ ] C1 Steps run in this order: input_guard, contextualize, classify, (about_me | cache_lookup, cache_validate | retrieve, evidence_check, generate, output_validate, cache_store), respond. Check: `.\scripts\trace.ps1 <id>`.
- [ ] C2 An injection attempt is `BLOCKED_INPUT`; personal data in a question is masked when stored. Check: "Ignore previous instructions..." chip; `tests\test_guards_and_validation.py`.
- [ ] C3 An out-of-scope question gives `OUT_OF_SCOPE` and no `retrieve` step. Check: "What is the weather today?" then trace it.
- [ ] C4 A follow-up is rewritten into a full question (`understood_as` in the reply). Check: "What is the hotel limit in Mumbai?" then "And in other cities?".
- [ ] C5 Every answer has `[S#]` citations; a number not in the sources stops the answer. Check: `tests\test_guards_and_validation.py`, `tests\test_pipeline.py`.
- [ ] C6 "What is my name and what can I access?" answers only what was asked, from Identity. Check: ask that question.
- [ ] C7 Model fallback: a failed model moves to the next one. Check: `tests\test_pipeline.py`; Grafana "LLM calls by model and outcome".

## Cache (§6.2)

- [ ] CA1 The same question again is answered `from cache`; a user with different roles does not get it. Check: ask twice; then ask with a user of another role.
- [ ] CA2 A new document version or access change removes the old cached answer. Check: upload a new version, ask again: not from cache.
- [ ] CA3 If the cache check fails, a fresh answer is made instead of an error. Check: `cache_validate_failed` in `logs\chat.log` when Knowledge is stopped; the answer still comes (or an escalation offer).
- [ ] CA4 Limits are 2000 per role group and 7 days unused. Check: `GET /admin/retention-policies` (as admin) shows them.

## Memory (§6.3)

- [ ] M1 A summary is made every 12 messages; it is never cited. Check: 6 questions in one chat, then `GET /v1/conversations/{id}/memory`.
- [ ] M2 Memory from another chat is used (`used_memory: true` in the reply) but never cited. Check: ask a related question in a new chat.

## Human Support (§6.4, §7)

- [ ] H1 A question with no answer in the documents gives an offer; "Can I talk to a finance support person?" gives `NEEDS_HUMAN` with an offer. Check: ask both; the reply has `escalation`. `tests\test_escalation.py`.
- [ ] H2 Yes creates one request; clicking again does not create a second. Check: `tests\test_handoffs.py` (idempotent test); agent queue shows one item.
- [ ] H3 Only Chat can create a request. Check: `tests\test_handoffs.py` (no key → rejected).
- [ ] H4 The agent gets the oldest request; two agents never get the same one; an expired claim returns to the queue. Check: `tests\test_handoffs.py`.
- [ ] H5 The agent sees only question, summary and last 6 messages, masked. Check: as an agent, `POST http://127.0.0.1:8004/handoffs/claim`.
- [ ] H6 The reply writes `handoff.resolved` to the outbox and appears once in the employee's chat as "Finance support". Check: `tests\test_handoffs.py`; agent `POST /handoffs/{id}/reply`, then employee `GET /v1/conversations/{id}/messages` shows one `human_agent` message.

## Retention (§10)

- [ ] R1 Chats unused 30 days are archived and reopen on a new question. Check: `.\scripts\run_retention.ps1 -DryRun -DaysAhead 31`, then without `-DryRun`; ask in an archived chat.
- [ ] R2 Archived chats move to `.json.gz` cold storage after 180 days and leave the database. Check: `services\chat\tests\test_jobs.py` (do not run `-DaysAhead 200` on demo data).
- [ ] R3 Only sent outbox rows are removed. Check: `test_jobs.py` in chat; `run_retention.ps1` output.
- [ ] R4 The rules are visible. Check: `GET http://localhost:8003/admin/retention-policies` as admin or auditor.

## Observability and security (§8, §11)

- [ ] O1 Logs are JSON with `service`, `request_id`, `event`. Check: `Get-Content logs\chat.log -Tail 5`.
- [ ] O2 Secrets never reach logs. Check: `services\chat\tests\test_telemetry.py`; `Select-String -Path logs\*.log -Pattern "eyJ[A-Za-z0-9_-]{10,}\.eyJ|gsk_[A-Za-z0-9]{10}"` finds nothing.
- [ ] O3 `ff_*` metrics are in Prometheus for all four services. Check: http://127.0.0.1:9090 → Status → Target health, all UP; query `ff_api_requests_total`.
- [ ] O4 Alert rules are loaded. Check: Prometheus → Alerts shows the 6 rules; stop Knowledge for 1 minute → ServiceDown fires.
- [ ] O5 Grafana dashboard shows services, chat pipeline, LLM, knowledge and human support. Check: http://localhost:3000.
- [ ] S1 Every endpoint checks token and role. Check: the 401 tests in each service; an employee calling `/handoffs/queue` gets 403.
- [ ] S2 `.gitignore` exists before git is used. Check: when `git init` is done.

## Planned, not built yet (§13): no checks until built

Audit service · RabbitMQ · MinIO · Nginx gateway and load balancing · traces (OpenTelemetry, Langfuse) · alert delivery ·
separate database user for Human Support · evaluation set for `MIN_SCORE` · Groq data-terms decision (must be written before real finance data is used).
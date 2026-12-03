# FinanceFlow AI: Design

Updated 23 Nov 2026 · describes what is built and running. 19 Nov: the old HTML test pages (Chat `/demo`, Human Support `/agent`, Knowledge `/admin`) were removed from the services and replaced by the React app in `frontend/`. 23 Nov: Docker setup added next to the native one (section 12); docs/P2P_DESIGN.md section 11 wins over "no Docker".

FinanceFlow AI answers employees' finance questions only from the company finance documents they are allowed to read. Every answer cites its sources. When the assistant cannot answer, it offers to pass the question to a finance support person, who replies in the same chat.

**How to read this:** sections 1–3 give the big picture. Sections 4–7 describe each service. Sections 8–12 cover the parts that run across services. Section 13 lists what is planned but not built yet.

---

## 1. What is built

| Area | In this version |
| --- | --- |
| Identity | Login with email and password, roles, access and refresh tokens, account lockout, user admin |
| Knowledge | Upload of finance documents (PDF, Word, Markdown, text), versions, access by role, hybrid search |
| Chat | Question pipeline with guardrails, answer cache, memory, citations and checked numbers |
| Human Support | Offer to escalate, shared queue for agents, claim, reply back into the chat |
| Retention | Archive, cold storage and clean-up jobs, run with one command |
| Observability | JSON logs with one request id across services, metrics, Prometheus alerts, Grafana dashboard |
| Frontend | React app (`frontend/`): chat, support desk, documents, users, retention, my account; screens by role |

**Goals**

- Answer only from documents the caller is allowed to read. The access check is inside the search query.
- Every answer carries checked citations. If that is not possible, the assistant says so and offers a person.
- Every service owns its own data, verifies tokens on its own, and can be tested on its own.

---

## 2. Architecture

```
 React frontend  http://127.0.0.1:5173   (Vite; /api/<service>/... is proxied to the service's port)
   │  the backend serves only APIs; each can also be tried at http://127.0.0.1:<port>/docs
   ▼
 ┌──────────┐  token check (JWKS)  ┌──────────┐
 │ Identity │◄──────────────────── │  every   │
 │  :8001   │                      │ service  │
 └──────────┘                      └──────────┘
 ┌──────────┐  search, citations   ┌──────────┐  create handoff,     ┌───────────────┐
 │Knowledge │◄─────────────────────│   Chat   │─────────────────────►│ Human Support │
 │  :8002   │                      │  :8003   │◄──── read reply ─────│     :8004     │
 └────┬─────┘                      └──┬───┬───┘                      └───────┬───────┘
      │                               │   │ Groq (LLM)                       │
 ff_knowledge_db + pgvector    ff_chat_db  Memurai (answer cache)       ff_support_db
 local folder (files)          Ollama (embeddings, shared with Knowledge)
```

| Service | Port | Database | Job |
| --- | --- | --- | --- |
| Identity | 8001 | ff_identity_db | Users, roles, login, tokens, JWKS |
| Knowledge | 8002 | ff_knowledge_db | Documents, versions, access rules, chunks, search |
| Chat | 8003 | ff_chat_db | Conversations, question pipeline, cache, memory, escalation offers |
| Human Support | 8004 | ff_support_db | Support queue, claims, agent replies |

**Rules between services**

- A service never reads another service's database. It calls an API.
- Every service checks the JWT itself with Identity's public keys (`/.well-known/jwks.json`, cached for one hour).
- Chat calls Knowledge with the employee's own token, so Knowledge applies the employee's own access.
- Every call carries the same `X-Request-ID`, so one question can be followed through all logs.
- Every change that other services may care about is written as an event to an `outbox_events` table in the same transaction (section 9).

---

## 3. Stack and main decisions

| Layer | Choice |
| --- | --- |
| Services | Python 3.13, FastAPI, Uvicorn, Pydantic v2, one folder per service: `services/<name>/` |
| Data | PostgreSQL 18, one database per service, SQLAlchemy 2 async + asyncpg, Alembic migrations per service |
| Vector search | pgvector (768 dimensions, HNSW index) plus PostgreSQL full-text search |
| Pipeline | LangGraph `StateGraph`, one run per question, no checkpointer |
| LLM | Groq: `openai/gpt-oss-20b` (light) and `openai/gpt-oss-120b` (heavy); optional local Ollama model as last fallback |
| Embeddings | Ollama `nomic-embed-text`, on the same machine (document text is embedded locally) |
| Cache | Memurai (Redis for Windows) natively; the `redis` container in Docker |
| File storage | `ObjectStore` interface: local folder (default, `STORAGE_BACKEND=local`) or S3-compatible storage such as MinIO (`STORAGE_BACKEND=s3`) |
| Shared packages | `packages/ff_observability` (logs, request id, metrics, health), `packages/ff_auth` (token check, roles) |
| Monitoring | Prometheus and Grafana, installed natively |
| Frontend | React 18 + Vite 5 in `frontend/`, plain CSS, no other libraries. Tests: Node's built-in test runner |
| Setup | Two ways, same ports and same behaviour: native Windows (every service a Uvicorn process) or Docker compose (one container per service, Nginx gateway in front). See section 12 |

| Decision | Choice |
| --- | --- |
| Login | Local email and password now; company SSO later |
| Tokens | 15-minute access token (RS256), 7-day refresh token that changes on every use |
| Access | By role, company-wide. Department-based access comes later |
| Document access | A document lists the roles that may read it. Search filters by the caller's roles inside SQL |
| Cache | Shared by users with the same set of roles; at most 2000 answers per role group; removed after 7 days without use |
| Escalation | The bot offers, the employee confirms. Nothing is sent without a "yes" |
| Support queue | One shared queue; an agent claims the oldest request for 15 minutes |
| Guardrails | Rule file plus an "unsafe" flag from the intent step. Personal data is masked; injection attempts and secrets are blocked |
| Retention | Chats archived after 30 days unused; 180 days later moved to compressed cold-storage files |

---

## 4. Identity service (port 8001)

**Tables:** `roles`, `users`, `user_roles` (role grant, optional expiry), `refresh_tokens`, `outbox_events`.

**Roles:** `employee`, `finance_support_agent`, `finance_admin`, `knowledge_admin`, `auditor`, and for P2P
(docs/P2P_DESIGN.md sections 2 and 8): `data_admin`, `procurement`, `partner`. The login page's Admin choices map to
roles: Finance agent = `finance_support_agent`, Data admin = `data_admin`, Auditor = `auditor`,
Procurement = `procurement`. The button only picks the first screen; the roles in the token decide access.

**Hierarchy (P2P, batch P1.2).** `users.reporting_manager_id` and `users.reporting_partner_id` (same-table foreign
keys). The hierarchy lives only in Identity; other services read it through the API. Rules: nobody is their own
manager or partner; manager and partner must exist and be active; the partner must hold the `partner` role; a
partner has no partner; no loops in the manager chain (writes take one advisory lock, so two edits cannot form a loop).
A user who is the manager or partner of an active user cannot be disabled (`409 in_use`). The `partner` role
cannot be revoked while active users name that person as partner (`409 partner_in_use`). Every change writes
`user.hierarchy_changed` (ids only) to the outbox.

**Login and tokens**

- Passwords are hashed with argon2id (minimum 12 characters). Hashing runs in a thread so the server stays responsive.
- An unknown email still runs a dummy hash, so response time does not reveal which emails exist.
- 5 wrong passwords lock the account for 15 minutes. A locked account gets the same `401 invalid_credentials` as a wrong password.
- The access token is a 15-minute RS256 JWT with `kid`, issuer `financeflow-identity` and audience `financeflow`. It carries the user's id, email, department and roles.
- The refresh token is random. Only its SHA-256 hash is stored. Each use gives a new one. Using an old one again revokes the whole token family.
- The private key is kept outside OneDrive (`C:\Users\<user>\.financeflow\identity_jwt_private.pem`). Old public keys can stay in JWKS for rotation.

**Endpoints**

| Endpoint | Who | What |
| --- | --- | --- |
| `POST /auth/login` | Anyone | Email and password → access and refresh token |
| `POST /auth/refresh` | Holder of a refresh token | New token pair |
| `POST /auth/logout` | Holder of a refresh token | Revokes it |
| `GET /.well-known/jwks.json` | Services | Public keys |
| `GET /users/me` | Signed-in user | Own profile and roles, reporting manager and partner (name, email), `is_partner` |
| `PUT /admin/users/{id}/hierarchy` | data_admin or finance_admin | Set or clear manager / partner (left out = keep, null = clear); nobody edits their own (`403 self_edit_forbidden`) |
| `GET /internal/users/{id}/hierarchy` | Services (`X-Service-Key` = `INTERNAL_SERVICE_KEY`) | Hierarchy for P2P and its worker; blocked at the gateway |
| `GET /internal/partners` | Services (`X-Service-Key`) | Active users with an active `partner` role (id, name, email): P2P's project owner dropdown and CSV `partner_email` lookup; blocked at the gateway |
| `GET, POST /admin/users` | finance_admin | List, create users |
| `POST /admin/users/{id}/disable` and `/enable` | finance_admin | Disabling also revokes refresh tokens; an admin cannot disable themselves |
| `POST /admin/users/{id}/roles`, `DELETE .../roles/{role}` | finance_admin | Grant or revoke a role; an admin cannot remove their own finance_admin |

**Command line:** `python -m app.cli create-admin | create-user | set-hierarchy | show-hierarchy` and
`python -m app.jobs housekeeping`. `set-hierarchy --email E [--manager-email M | --no-manager]
[--partner-email P | --no-partner]` follows the same rules as the API (actor `cli`).

---

## 5. Knowledge service (port 8002)

**Tables:** `documents`, `document_versions`, `document_chunks` (text, `vector(768)`, generated `tsvector`), `document_access` (document, role), `outbox_events`.

**Upload and processing**

1. A knowledge admin uploads a file (PDF, DOCX, MD or TXT, up to 25 MB). The file goes to the file store: the local storage folder (default) or a MinIO bucket when `STORAGE_BACKEND=s3` (settings `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`).
2. Processing starts right away in the same service (behind an `IngestQueue` interface): extract text, split into chunks of about 2000 characters with 200 overlap, embed with `search_document:` prefix.
3. In one transaction the chunks are saved, the version becomes `ready`, the document points to it, and the old version becomes `superseded` and loses its chunks.
4. A file with no extractable text (for example a scan) is marked `failed` with a reason. An older version keeps serving.

**Search** (`POST /search`)

- Vector search and full-text search each return 30 candidates. They are merged with Reciprocal Rank Fusion.
- The filter `role_key = ANY(:roles)` is inside the SQL, using the roles from the verified token. A user can never get a chunk they may not read.
- The query is embedded with the `search_query:` prefix.
- Order (P5, owner decision 2 Dec): the Ollama embedding and the keyword SQL run at the same time (one HTTP call
  and one query; never two queries on the same session at once); the vector SQL runs after the embedding. The keyword
  leg has no question vector yet, so the cosine similarity of chunks found only by keywords is read afterwards with
  the same expression. Results, ranks and tie order are the same as before (`tests/test_search_parallel.py`). If the
  embedding fails, its error is raised as before.

**Endpoints**

| Endpoint | Who | What |
| --- | --- | --- |
| `POST /documents` | knowledge_admin | Upload a new document with its roles (202) |
| `POST /documents/{id}/versions` | knowledge_admin | New version; 409 if the file is identical |
| `GET /documents`, `GET /documents/{id}` | knowledge_admin | List, details with versions |
| `POST /documents/{id}/retire`, `/restore` | knowledge_admin | Take out of search or bring back |
| `PUT /documents/{id}/access` | knowledge_admin | Change which roles may read it |
| `POST /versions/{id}/reprocess` | knowledge_admin | Process a failed version again |
| `POST /search` | Signed-in user | Search within the caller's access |
| `POST /citations/validate` | Signed-in user | Are these document versions still current and readable by the caller? |
| `GET /admin/usage?from=&to=` or `?all=true` | finance_admin, data_admin or auditor (read only) | Exact embedding tokens from Knowledge's own `llm_usage` table (section 6.6) |

Embeddings call the `ollama` client's `embed()` directly (the same request LangChain's `OllamaEmbeddings` sends) because its reply carries `prompt_eval_count`. Every search query (`embed_query`) and every ingestion batch (`embed_document`) writes one `llm_usage` row; ingestion runs in the background with its own usage context (uploader, upload request id) and its own session. Readiness pings count in the metrics (`health_check`) but write no row.

---

## 6. Chat service (port 8003)

**Tables:** `conversations`, `messages` (user, assistant and `human_agent` messages; escalation offer and handoff fields; `p2p_step`, the open purchase step, 6.7), `conversation_summaries` (with embedding), `message_feedback`, `outbox_events`.

### 6.1 The question pipeline

One LangGraph run per question. Each step is a node, and each node's time and result is logged as `pipeline_step`.

| Step | What it does | Can end with |
| --- | --- | --- |
| `input_guard` | Length limit (2000), blocks injection attempts and secrets, masks personal data | `BLOCKED_INPUT` |
| `classify` | Intent of the employee's ORIGINAL message, with the last 2 messages as context only: finance question, greeting, about me, purchase request, ticket status, my projects, out of scope, unsafe, needs a person; also "cacheable" (light model). Runs before the rewrite (P1.5: a rewrite once turned "I need 2 laptops" into a process question) | `GREETING`, `OUT_OF_SCOPE`, `BLOCKED_INPUT`, `NEEDS_HUMAN` |
| `contextualize` | Finance questions only: rewrites a follow-up ("and in other cities?") into a full question for search and the cache key, using recent turns and memory (light model) | |
| `about_me` | Answers "what is my name / what can I access" from Identity `/users/me`. Only what was asked | `ANSWERED` |
| `purchase` | P2P Request agent (6.7): a new purchase request (intent `purchase_request`) or the answer to the open purchase step | `ANSWERED`, `NEEDS_HUMAN`, `SERVICE_ERROR` |
| `p2p_status` | "What is the status of my request?" (intent `ticket_status`) from P2P `/my/tickets` | `ANSWERED`, `SERVICE_ERROR` |
| `p2p_projects` | "Which projects are running under me?" (intent `my_projects`, partners only) from P2P `/my/projects` | `ANSWERED`, `SERVICE_ERROR` |
| `cache_lookup` | Looks for a cached answer for this role group | |
| `cache_validate` | Asks Knowledge whether the cited versions are still current and readable. If not, deletes the entry | `ANSWERED` (from cache) |
| `retrieve` | Knowledge search, top 6 chunks | `SERVICE_ERROR` |
| `evidence_check` | Best chunk must score at least 0.60; top 5 become sources | `NO_EVIDENCE` |
| `generate` | Answer from the sources only, with markers `[S1]`, `[S2]` (heavy model) | `SERVICE_ERROR` |
| `output_validate` | Markers are normalised; every cited source must exist; every number in the answer must appear in the cited sources; amounts are digits, never number words (hazaar, lakh, lac, crore, sau, thousand, hundred, million; whole words, any case; allowed only when the cited source uses the same word; reason `NUMBER_IN_WORDS`) | `NO_EVIDENCE` |
| `cache_store` | Saves the answer for the role group | |
| `respond` | Builds the reply for every status | |

**What a purchase is (owner decisions 2 Dec):** `purchase_request` is only goods or a repair / maintenance service
the company buys for work. Booking or ordering a ticket (flight, train, bus), hotel, cab, car or food, and anything for
a friend, family or personal use, is a `finance_question`; the answer prompt then says in one sentence that the
assistant cannot book or order, and gives the policy. The purchase extraction returns intent `change_topic` for these,
and plain code (`hinglish.not_a_purchase`: whole words; "ticket" only with a travel word, or with a city when the
message has none of our own ticket words raise / number / status / approval / an RT number, because our own requests
are RT tickets and delivery addresses are cities) checks the item, and the whole message while an item is being described. The dialog then
ends: an open step goes to `classify` (it had none yet); a new request that classify already labelled goes straight
to `contextualize` as a finance question (graph edge purchase → contextualize, never a second classify call). The
catalogue search and the procurement offer never run for these. Food is never a purchase (pantry items too, for now).

**Reply language (owner decisions 2 Dec):** `classify` also returns `language` (`en` | `hinglish`; Hindi in any
script counts as hinglish; missing = en), in the same call. In an open purchase step the purchase extraction returns
it, and a button reply keeps the language saved on the step. The answer prompt (`prompts.answer_system`) and every
fixed reply Chat writes (`app/texts.py`: refusals, escalation offer, purchase dialog; button labels, while button
reply texts stay English) use it; Hinglish is Roman script. Documents stay English; `contextualize` writes the search
question in English and also runs on a first Hinglish message. Texts from the P2P service itself stay English for
now. Fallback in plain code (`hinglish.looks_hinglish`, 2 or more clear Hinglish words): a model "en" becomes
"hinglish" in classify and in the purchase extraction (never the other way), and a message blocked before classify gets
its refusal in the same way. The answer prompt asks for amounts and counts in digits and for limits as the documents state them (per night,
day, trip, month), never multiplied or added, and no numbers repeated from the question. PROMPT_VERSION answer-v4.

**Model fallback:** light model → heavy model → local Ollama model (if configured). A failed or empty reply moves to the next model. Light-tier requests (contextualize, classify, purchase extraction) give each Groq attempt at most `GROQ_LIGHT_TIMEOUT_S` (default 10 s) before the next model; heavy-tier requests keep `GROQ_TIMEOUT_S` (30 s).

**Model-call middleware** (`app/llm/provider.py`, P2P_DESIGN section 10): every call goes through one chain: input guard → PII mask → retry/fallback → for each model: model call → token and cost log → output check. Guard and mask use the existing `InputGuard` and only touch the text the caller marks as `user_input` (the employee's question), never system prompts or document sources; the pipeline already guards and masks that text, so the chain changes nothing for today's calls. There is no backoff retry yet (one attempt per model, as before).

### 6.2 Answer cache

- Key: hash of the sorted role keys, the prompt version, the reply language and the rewritten question (a Hinglish
  answer is never served to an English question). Department is not part of the key.
- Memurai keys: `ans:{key}` for the answer and a sorted set `ans:lru:{scope}` per role group.
- At most 2000 answers per role group (least recently used removed first). An answer unused for 7 days expires.
- Follow-up questions that depend on the chat are not cached.
- The cache entry also stores the exact total tokens and cost of the `generate` call that made the answer. A hit writes an `llm_usage` row with step `cache_hit`, `tokens_saved` and `cost_saved_inr` (only the generate call is saved; contextualize and classify still run on a hit).
- A cached answer is served only after `cache_validate`. A new document version or an access change makes old answers fail the check, so they are dropped. If the check itself fails, the cache is skipped and a fresh answer is made.

### 6.3 Memory

- The last 6 turns of the chat go into the rewrite step.
- After every 12 messages a summary is made in the background and stored with an embedding.
- Summaries of the user's other chats that are close in meaning (similarity at least 0.60) are added as background. Memory is never used as evidence or cited.

### 6.4 Escalation to a person

1. The run ends with `NO_EVIDENCE`, `SERVICE_ERROR` (Knowledge or model down) or `NEEDS_HUMAN`. The reply offers a finance support agent. Reason: `insufficient_evidence`, `validation_failed`, `knowledge_unavailable`, `llm_unavailable` or `user_requested`. The offer is valid for 24 hours.
2. The employee clicks yes: `POST /v1/chat/{request_id}/escalate`. Chat sends the masked question, the latest summary and the last 6 messages to Human Support. Calling it again returns the same request.
3. When the chat's messages are read (`GET /v1/conversations/{id}/messages`), Chat asks Human Support for the status. A reply is saved once as a `human_agent` message and shown as "Finance support".

### 6.5 Endpoints

| Endpoint | What |
| --- | --- |
| `POST /v1/chat` | Ask a question (new or existing chat; an archived chat reopens). Returns answer, status, citations, cache flag, escalation offer, request id |
| `POST /v1/chat/{request_id}/escalate` | Confirm the escalation offer (202) |
| `GET /v1/conversations` | The user's chats |
| `GET /v1/conversations/{id}/messages` | Messages, including support replies |
| `GET /v1/conversations/{id}/memory` | Summaries of this chat |
| `POST /v1/conversations/{id}/reopen` | Reopen an archived chat |
| `POST /v1/messages/{id}/feedback` | Thumbs up or down |
| `GET /admin/retention-policies` | finance_admin or auditor: current retention rules |
| `GET /admin/usage?from=&to=` or `?all=true` | finance_admin, data_admin or auditor (read only): exact token usage, see 6.6 |

### 6.6 Token usage (added 24 Nov)

- Table `llm_usage` in `ff_chat_db` (and the same table in `ff_knowledge_db` for embeddings): request_id, user_id, role (role group), service, step, provider, model, prompt/completion/total tokens, `cached_prompt_tokens`, success, latency_ms, cost_inr, tokens_saved, cost_saved_inr.
- Only numbers the provider returns: Groq `usage.prompt_tokens / completion_tokens / total_tokens` and `prompt_tokens_details.cached_tokens` (missing → 0); Ollama chat `prompt_eval_count / eval_count`; Ollama embed `prompt_eval_count`. No usage → NULL, counted as `usage_missing`. Nothing is estimated.
- One row per attempt, failed fallback attempts too (success false); an empty answer is a failed row that keeps its tokens.
- Cost: `(prompt − cached) × input + cached × cached_input + completion × output`, prices in INR per 1M tokens from `LLM_PRICES_INR` (`cached_input` falls back to `input`; a model without a price gets cost NULL). Local Ollama models cost 0.
- Steps: `contextualize`, `classify`, `generate`, `purchase`, `summarize`, `memory_embed`, `summary_embed`, `cache_hit` (Chat); `embed_query`, `embed_document` (Knowledge); P2P through `/internal/llm/json`: `p2p_quote_read`, `p2p_po_date_read`, `p2p_invoice_read`, `p2p_quote_explain` (C4).
- C4 provider middleware step 2b (context): only `p2p_quote_explain` may send a facts block (`CONTEXT_STEPS`); it is input-guarded, PII-masked and capped at `LLM_CONTEXT_MAX_CHARS` (3000) before any model call. The reader steps never get context (they read only the vendor's document; history must not bias them). See P2P_DESIGN section 10.
- Rows are saved with the answer in the same commit (in a savepoint, so a usage problem never fails the answer); background work (summary, ingestion) has its own usage context and session.
- `GET /admin/usage?from=&to=` (UTC days, both included, default today, at most 400 days): totals plus `by_day`, `by_step`, `by_model`, straight from the table. Chat adds Knowledge's own report as `knowledge` (or `"unavailable"`), because Chat cannot read Knowledge's database.
- C0: `?all=true` reports from the first stored day. Totals and groups also carry `fallbacks` (successful calls after a failed attempt in the same request and step; calls without a request id are not counted). `price_missing` names the models of the fallback chains without an input/output price in `LLM_PRICES_INR`; Chat logs `llm_price_missing` (model names only) at startup. Their cost stays NULL, never a silent 0.
- C0 Usage & cost page (frontend, finance admin and data admin): Today / This month / Date range / All time; tables by service, step (P2P steps shown "P2P (via Chat): …"), model and day; tokens, calls, failures, fallbacks, cache savings; CSV export built in the browser. A guard test (`services/chat/tests/test_usage_c0.py`) fails when code outside `app/llm/provider.py` names a model client (Groq SDK, ChatGroq, ChatOllama, Ollama `/api/chat`).

### 6.7 P2P Request agent (Batch P1.5, P2P_DESIGN sections 4, 8, 9, 10)

- Chat calls P2P directly on `P2P_URL` (default `http://127.0.0.1:8005`, Docker `http://p2p:8005`): the gateway blocks `/internal`. Every call sends the employee's own token and `X-Request-ID`; `/internal` calls also send `X-Service-Key` (`INTERNAL_SERVICE_KEY`). The requester is never in a body.
- A purchase takes several messages. The open step (`need_details`, `choose_item`, `need_codes`, `need_confirm`), the facts collected so far, the item choices and the reply buttons are saved on the assistant message in `messages.p2p_step` (JSONB, migration c0005). The next message of the chat continues from the last answer's step (`input_guard` → `purchase`), skipping contextualize and classify. LangGraph never holds a purchase between messages; the purchase itself lives in P2P.
- The only AI step reads item, quantity, need-by date, delivery location, codes, an item choice and the intent (`continue`, `confirm`, `cancel`, `insist`, `other`) from the message: LangChain `ChatPromptTemplate` + `PydanticOutputParser` around `LLMClient.complete(tier="light", json_mode=True)`, so the middleware chain and the token log apply (`llm_usage.step` = `purchase`). A reply that does not parse is retried once; then the bot asks again.
- Plain code does the rest: catalogue search (one match is used, several become choices, none is said), quantity > 0 and date today or later, then the P2P estimate, codes and confirm calls. Estimates, approver names, budget holds and ticket numbers are P2P's own text; the model never writes a number. No citations, never cached.
- `cancel` ends the step; `other` ends it and answers the message the normal way; `insist` after a wrong code gives `NEEDS_HUMAN` (escalation offer `user_requested`). P2P down gives `SERVICE_ERROR` with reason `P2P_UNAVAILABLE` and no offer. A blocked message keeps the open step.
- Replies carry `actions: [{label, reply}]` (also in the SSE `answer` event and in `GET /v1/conversations/{id}/messages`); clicking one sends `reply` as the next message.
- English, Hindi and Hinglish: the prompt teaches "chahiye", "N tarik tak" (the Nth of this month, or next month when passed), "kal", "parso", "agle hafte" and Hindi numbers; plain-code fallbacks (`app/pipeline/hinglish.py`) fill a missed "N tarik"/kal/parso/agle hafte date and a missed "kab tak aayega"-type question. Purchase facts in a message always mean the purchase goes on (never `other`). A question about the delivery time is answered from P2P's lead time ("Usual delivery takes X to Y days …") and the step stays.
- Lead-time warning (step `confirm_date`): a need-by date earlier than today + the shortest lead time gets "Usual delivery takes X to Y days; <date> may be too soon. Keep this date or choose a later one?" with Keep / Choose a later date buttons. A warning only.
- Replies in `confirm_date` (P1.5 bug E), checked in this order: a button reply; a date the code can read (N tarik, kal, parso, agle hafte); later words (later, later one, aage wali, aage ki date, baad ki date, baad wali) → "Please tell me the new need-by date."; keep words (keep, same date, ok keep, theek hai, thik hai, chalega, yahi date; never with a negation such as nahi/not/mat, a digit or a month name, and bare "ok" is not keep). These need no model call. Anything else goes to the extraction: a new date runs the lead-time check again; project/task codes are kept and checked with P2P right after the estimate in the same turn; an address or quantity is updated, and a delivery-time question answered. Each of these then asks the date again once in shorter words. A reply with nothing usable gets "I did not catch that. …", and the next one gets "Please type a new date (for example 2 Dec) or say keep."; the full warning is never repeated, and every reply carries the buttons. An unrelated question ends the dialog (owner decision).
- Changing the date later (P1.5 bug F): in `need_codes` or `need_confirm`, a later reply with a date word ("mujhe later date pr chahiye") or a new explicit date ("30 tk", "28 tarik", "by 30th", "2 Dec") reopens the date. Relative words (kal, parso) are not read by code in these two steps. The bot asks for the new date, or uses the given one, and runs the lead-time check again. A new estimate is made under a new request id, so P2P makes a new requisition; the old one stays an unsubmitted draft. Codes given before are kept and checked again right after the new estimate.
- Status question inside the dialog (P1.5 bug G): at any open step (not after the ticket), a status question (code words: status, any update, RT number, kya hua, kahan tak pahuncha; or the extraction intent `status`) gets the normal status answer plus one line "Back to your new request: <open question>". The step, slots and buttons stay.
- Dates read by code: "N tarik/tk/tak", an ordinal only after by/till/until/before or next to a month ("by 30th", "30th Nov"), day + month ("2 Dec", "Dec 2"). A bare ordinal is never a date ("5th floor", "2nd main road").
- Message order: the question is saved with the time the request arrived and the answer after it; every read of messages sorts by `created_at`, then user before assistant before human_agent.
- Model calls: a new purchase is classify + purchase (2 calls); an open step is 1 call; a button reply (Yes, Cancel, an item choice, Keep date, Choose a later date) is recognised by code with no model call.
- Context of the AI step (same as `contextualize`): this chat's latest summary (max 600 characters), the last 6 stored messages (already masked, max 300 characters each) and the current slots of `p2p_step`. Only the latest message is `user_input` (guard + masking in the middleware).
- Item words: the AI gives the singular base noun; P2P `/internal/items/search` also matches every word or its simple singular (strip "es"/"s") in item code, name or description (all words must match, at most 10 results).
- Fields are filled only from the latest message; history and slots help understanding and are never copied (P1.5 fix D6). A message with a project or task code is handled as codes. An address change needs intent `change_address` and an address different from the slot (case, spaces and punctuation ignored); the same address again does nothing (no P2P call, no event).
- Delivery address: intent `change_address` at any open step before the ticket (delivery or address talk is never `other`). With an address: "Delivery address updated to …" and the same question and buttons of the step; without one the bot asks for it (`awaiting_address`) and reads the next message as the address. Before the estimate it is only a slot; after it Chat calls P2P `PATCH /internal/requests/{id}/delivery` (draft, codes_ok, on_hold_budget; submitted → 409 `already_submitted`; event `p2p.request_updated` with `field` only, never the address). After the ticket the step is `raised` for one message: an address change gets "Your request RTxxxxxxx is already raised; finance support will update the address on the ticket."
- Waiting for the partner (owner decisions 2 Dec): at `need_codes` / `need_confirm`, extraction intent `wait` (or
  the code fallback `hinglish.waits_for_someone`, only when the message has no facts) keeps the draft unchanged and
  replies "Okay, I have kept your request: <item, quantity, delivery, need-by>. Send me the project code and task
  code here any time." (at `need_confirm`: "Reply yes here any time to send it for approval." with the yes button).
- The same order again: while a request has no item yet, intent `reuse` (or `hinglish.refers_back`) offers the
  requester's OWN newest earlier draft or stopped request (step `offer_earlier`, buttons Use this request / Start a
  new one / Cancel). Source: Chat's `messages.p2p_step` filtered by the verified user id (`memory.P2PDrafts`,
  read only by the purchase node; index `idx_messages_user_p2p`, c0006), last `P2P_DRAFT_REUSE_DAYS` (7) days; a
  raised request and a draft that was started again are never offered. On use: a NEW request id with `reused_from`,
  values from the latest message win, codes are never copied, the need-by date goes through the normal rules (past
  → asked again, too soon → the lead-time warning), then a new P2P estimate (today's prices) and the code question.
  A draft started again elsewhere is never continued in its old chat: "This request was started again in a newer
  chat. Please continue there." with [Start a new one]. The earlier draft goes to the extraction as the provider's
  facts block (`{"earlier_request": …}`: item name, quantity, need-by, address cut at 60 characters; guarded and
  PII-masked like every context block; refused → the message is read without it). Texts: `app/pipeline/p2p_texts.py`.
  PROMPT_VERSION answer-v3 (classify example "same order again").

**Statuses:** `ANSWERED`, `NO_EVIDENCE`, `BLOCKED_INPUT`, `OUT_OF_SCOPE`, `GREETING`, `NEEDS_HUMAN`, `SERVICE_ERROR`.

---

## 7. Human Support service (port 8004)

**Tables:** `handoff_requests` (question, summary, last messages, reason, status, claim), `handoff_events` (created, claimed, renewed, released, lease_expired, replied, cancelled; the reply text is stored here), `outbox_events`.

**Rules**

- Only Chat can create a request. It sends the shared `INTERNAL_SERVICE_KEY` together with the employee's token. The employee is taken from the token, never from the request body.
- One request per `request_id`, so a double click never creates two.
- An agent takes the oldest open request with one SQL statement (`FOR UPDATE SKIP LOCKED`). Two agents never get the same request.
- A claim lasts 15 minutes and can be renewed. An expired claim goes back to the queue.
- The agent sees only the question, the summary and the last 6 messages, all masked. Never the whole chat or other chats.
- A reply sets the request to `resolved` and writes `handoff.resolved` to the outbox in the same transaction.

**Endpoints**

| Endpoint | Who | What |
| --- | --- | --- |
| `POST /handoffs` | Chat service | Create a request (201, or 200 if it exists) |
| `GET /handoffs/queue` | finance_support_agent | Open requests, oldest first |
| `GET /handoffs/mine` | finance_support_agent | Requests I hold |
| `POST /handoffs/claim` | finance_support_agent | Take the oldest; 204 if the queue is empty |
| `POST /handoffs/{id}/renew`, `/release`, `/reply` | The agent holding it | Keep, give back, answer |
| `POST /handoffs/{id}/cancel` | The employee who asked | Cancel while open or claimed |
| `GET /handoffs/{id}` | Agent, or the employee who asked | Status and reply |

---

## 8. Security

- Secrets live only in `.env` files (never in code or logs): database URLs per service, `GROQ_API_KEY` in `services/chat/.env`, `INTERNAL_SERVICE_KEY` in the root `.env`. The JWT private key is outside the project folder.
- Every log line passes a masking filter: tokens, `Bearer` values, Groq keys, passwords, database passwords and private keys become `***`.
- Personal data in questions is masked before it is stored or sent to support.
- Every endpoint checks the token and role itself. Someone else's chat or request returns 404, the same as a missing one.
- The backend serves only APIs, no web pages, so no CORS is configured. The React frontend reaches every service through one address: the Vite proxy natively, the Nginx gateway in Docker.
- The frontend keeps the access and refresh token in the tab's `sessionStorage` (gone when the tab closes). It hides screens the user's roles cannot use, but that is only for a tidy menu: every service still checks the token and role.
- Before `git init`: add a `.gitignore` for `.env`, `.venv`, `logs`, `__pycache__`, `*.egg-info`, `frontend/node_modules` and `frontend/dist`.

---

## 9. Events and the outbox

Every service writes events to its own `outbox_events` table in the same transaction as the change, so an event is never lost. Names follow `area.action`.

| Service | Events |
| --- | --- |
| Identity | `user.created`, `user.disabled`, `user.enabled`, role grant and revoke |
| Knowledge | `document.ingested`, `document.failed` and document admin changes |
| Chat | `question.answered`, `question.escalation_offered`, `handoff.requested`, `handoff.reply_delivered`, `feedback.given`, `conversation.archived`, `conversation.reopened`, `conversation.cold_stored` |
| Human Support | `handoff.requested`, `handoff.claimed`, `handoff.cancelled`, `handoff.resolved` |

In this version no message broker sends the events on; they stay in the outbox. Chat reads support replies through the Human Support API instead.

---

## 10. Retention

| Data | Rule | Done by |
| --- | --- | --- |
| Chat | Archived after 30 days without a message. Still readable; a new question reopens it | Chat job |
| Archived chat | 180 days after archiving: written to `C:\financeflow\cold\chat\YYYY\MM\{id}.json.gz`, then removed from the database | Chat job |
| Open purchase step (`messages.p2p_step`) | Part of its message: follows the chat rules above (no rule of its own) | Chat job |
| Cached answer | Removed after 7 days unused | Memurai expiry |
| Refresh tokens | Removed 7 days after expiry | Identity job |
| Outbox events | Removed 7 days after being sent. Unsent events are never removed | Every service |
| Token usage (`llm_usage`) | Removed 13 months after the call (`LLM_USAGE_RETENTION_MONTHS`) | Chat retention job, Knowledge housekeeping job |

One command runs all jobs: `.\scripts\run_retention.ps1` with `-DryRun` (count only) and `-DaysAhead N` (for demos). `scripts\register_retention_task.ps1` can schedule it every night at 02:30. A cold-storage file can be read with `python -m app.jobs show-cold <conversation_id>`.

---

## 11. Observability

**Logs:** one JSON line per event, with `ts`, `level`, `service`, `request_id` and `event`. `scripts\start_all.ps1` writes them to `logs\<service>.log`. `scripts\trace.ps1 <request_id>` prints the whole path of one question across services.

**Health:** `/health/live` (process is up) and `/health/ready` (database and other dependencies answer) on every service.

**Metrics** (`/metrics` on every service):

| Metric | Shows |
| --- | --- |
| `ff_api_requests_total`, `ff_api_request_seconds` | Requests, status codes and time per route |
| `ff_pipeline_step_total`, `ff_pipeline_step_seconds` | Each pipeline step's result and time |
| `ff_cache_lookups_total` | Cache hit, miss, off, invalidated |
| `ff_llm_calls_total`, `ff_llm_tokens_total`, `ff_llm_call_seconds` | Calls per model and outcome (fallback visible), tokens, latency |
| `ff_answers_rejected_total` | Answers stopped by output validation |
| `ff_ingest_total`, `ff_ingest_chunks_total` | Document processing results |
| `ff_escalations_total`, `ff_handoff_events_total` | Escalation offers, confirmations, replies; queue events |
| `ff_secrets_masked_total` | Secrets removed from logs |
| `ff_llm_usage_tokens_total{service,step,model,type}` | Exact prompt and completion tokens from the provider (one `llm_usage` log line per attempt) |
| `ff_llm_cost_inr_total{model}`, `ff_llm_cost_saved_inr_total{model}` | Cost of model calls; cost not spent thanks to cache hits |
| `ff_llm_tokens_saved_total{role}` | Generate tokens saved by cache hits, per role group |
| `ff_llm_usage_missing_total{model}` | Successful calls that returned no usage |
| `ff_llm_usage_cost_inr_total{service,step,model}` | P4.2: cost per step (from the same `llm_usage` line; the per-model metric stays) |
| `ff_llm_fallbacks_total{tier,model}`, `ff_llm_all_failed_total{tier}` | P4.2: an answer from a later model in the chain; no model answered |
| `ff_llm_guard_blocks_total{step}` | P4.2: requests stopped by the input guard (no model called) |
| `ff_p2p_*_events_total{event}` and the P2P gauges | P2P counters from log events; gauges (open tickets, overdue timers, holds, reviews, exceptions, payments due, amount paid, budgets) from the P2P read-only collector (P2P_DESIGN.md section 11) |
| `ff_p2p_worker_last_tick_timestamp_seconds`, `ff_p2p_worker_tick_seconds` | P4.2: the P2P worker's heartbeat, served by the worker itself (job `p2p_worker`) |

These metrics are made from the log events the code already writes, so business code has no metric calls.

**Prometheus** (port 9090, config in `monitoring/prometheus.yml`) reads every service (and, from P4.2, the P2P worker) every 5 seconds. Alert rules (`monitoring/alert_rules.yml`): service down, server errors, LLM fallback used, document processing failed, slow chat answers, support request waiting 15 minutes. Alerts are visible in Prometheus; sending them by email or chat comes later.

**Grafana** (port 3000) dashboard `monitoring/grafana/financeflow-dashboard.json`: services, chat pipeline, LLM, knowledge, human support, and "Tokens and cost (today)": tokens by step, tokens saved, cost vs saved cost, cache hit %, tokens per answer, calls without usage. Grafana's numbers come from Prometheus `increase()` and can be a few percent off; the exact numbers are `GET /admin/usage`.

**Pipeline monitor (P5, demo only; owner decisions 2 Dec).** An admin page (React `#/pipeline`, finance_admin,
data_admin and finance_support_agent) that plays real runs live: the chat graph (nodes and edges from
`get_graph()`), the RAG search inside `retrieve`, and the context layer of P2P's "Explain".
- Off unless `PIPELINE_VIEW_ENABLED=true` (root `.env`; compose passes it to every service, default false). Off = no
  Redis connection, no event, no extra query, and both endpoints answer 404.
- Publisher `ff_observability/pipeline_events.py` (Chat, Knowledge, P2P API; the P2P worker never explains, so it does
  not start it): fire and forget through a bounded in-process queue (1000) and one sender task to the Redis pub/sub
  channel `ff:pipeline:events` (0.5 s timeout; a drop is logged at most once a minute). Nothing is stored.
- Event `{v, graph: chat|rag|context, run_id, step, state: running|done, ms, result, ts, service, detail}`. `run_id`
  is the request id (X-Request-ID), which Chat already sends to Knowledge. `detail` passes an allow-list of key names
  (strings ≤ 120 characters, lists ≤ 50, event ≤ 8 KB): codes, counts, scores, ranks, model names and token numbers.
  Never the question, the answer, chunk text, emails, people's ids or amounts outside the facts JSON. The only
  free-form object is P2P's facts JSON, exactly as masked for the model.
- Chat `GET /admin/pipeline/graph` and `GET /admin/pipeline/stream` (SSE; the page reads it with `fetch()` and the
  Authorization header, never a token in the URL; gateway path `/api/chat/admin/pipeline/...`, unbuffered). The
  setting is checked before the token, then the roles. At most 5 open streams per Chat process (429), Redis down = 503,
  a heartbeat every 15 s, and the stream ends when the token expires (the page reconnects).
- Per viewer: a RAG row's document title and section are shown only when the viewer has one of that document's roles
  (Knowledge sends the roles; Chat removes them), otherwise "Document (no access)". Facts JSON values are shown only
  to finance_admin and finance_support_agent; data_admin sees the keys with "•••" and the size.
- The page shows the latest 3 runs in browser memory only, with Replay. At least 650 ms per hop so people can follow;
  the nodes show the real ms.

**ProcureMate dashboards (P4.2)**, provisioned from files in Docker (`monitoring/grafana/provisioning/`, folder ProcureMate, datasource uid `prometheus`, no edits in the UI, anonymous access off, admin password from the root `.env`): `monitoring/grafana/dashboards/procuremate/` Service health (up, requests, 4xx/5xx, p95 per service, P2P worker heartbeat age, collector status), LLM tokens and cost (per day by tier, model and step; cost per day and for the period; p95 model time; fallbacks, failures, guard blocks), P2P operations and P2P budgets. Prometheus also scrapes `p2p_worker` (port 9105, Docker network only). Redis and PostgreSQL have no exporter yet. Prometheus and Grafana have healthchecks; `scripts\docker_smoke.ps1` checks Grafana `/api/health` and that every Prometheus target is up (it reads no `.env` file).

---

## 12. Running it

**Needs on the machine:** PostgreSQL 18 with pgvector, Memurai, Ollama with `nomic-embed-text`, a Groq API key, Prometheus (`C:\financeflow\tools\prometheus`), Grafana, Node.js (for the frontend).

| Script | What |
| --- | --- |
| `scripts\start_all.ps1` | Starts all four services, logs to `logs\` |
| `scripts\start_frontend.ps1` | Starts the React frontend on http://127.0.0.1:5173 (runs `npm install` the first time) |
| `scripts\start_monitoring.ps1` | Starts Prometheus and shows target health |
| `scripts\ff.ps1` | Helpers for PowerShell: `Get-FFToken`, `FF-Auth` |
| `scripts\trace.ps1 <id>` | Timeline of one request |
| `scripts\run_retention.ps1` | All retention jobs |
| `scripts\setup_human_support.ps1` | One-time setup for Human Support |

**Tests** (`python -m pytest -q` in each service folder; database tests run inside a transaction that is rolled back): Identity 59, Knowledge 34, Chat 62, Human Support 6. Docker files: `python -m pytest docker\tests` from the project root (30, no Docker needed). Frontend: `npm test` in `frontend` (14 tests, no backend needed).

### 12.1 Run with Docker (added 23 Nov)

Details and commands: `README.md`, section "Run with Docker". The native scripts above keep working; only one of the two setups can run at a time because they use the same ports.

| Profile | Containers | RAM (about) |
| --- | --- | --- |
| `core` (default) | postgres (pgvector, PostgreSQL 18), redis, migrate (one-off `alembic upgrade head` for every service), identity, knowledge, chat, human_support, nginx | 2.5 GB |
| `full` | core + rabbitmq (with management UI), prometheus, grafana, postgres-exporter (+ pg-monitor-init), redis-exporter | 3 GB |
| `storage` | minio (+ minio-init for the buckets). C1: separate because MinIO no longer publishes free images; `docker_up.ps1 -Profile storage` = full + storage once `MINIO_IMAGE` is set | +0.3 GB |

- C1 exporters (full): `pg-monitor-init` creates or updates the user `ff_monitor` (role `pg_monitor` only: statistics, no table data; password from `MONITOR_DB_PASSWORD` in the root `.env`, read with psql `\getenv`, never a command argument). `postgres-exporter` (9187) and `redis-exporter` (9121) are reachable only inside the Docker network; Prometheus jobs `postgres` and `redis`; the ProcureMate "Service health" dashboard shows up, connections, database size, Redis memory, hits and misses; `docker_smoke` fails when either target is missing or down.

- Same ports as native: services 8001-8004, bound to 127.0.0.1. Ollama stays on the Windows host (`http://host.docker.internal:11434`).
- Mode of each service in Docker: Identity and Human Support only PostgreSQL. Knowledge: local folder on a Docker volume (`/data/files`) and in-process ingestion, as native; MinIO only with `STORAGE_BACKEND=s3`. Chat: Redis container for the cache, cold storage on a volume (`/data/cold`). RabbitMQ runs in `full` but no service uses it yet (section 13).
- Nginx (`http://localhost`, or `:8080` when Windows already uses port 80) serves the React app and routes `/api/<service>/...` like the Vite proxy, plus direct paths (`/auth`, `/users`, `/.well-known`, `/admin/users` → Identity; `/v1`, `/admin/retention-policies` → Chat with SSE unbuffered; `/documents`, other `/admin` → Knowledge; `/handoffs`, `/agent` → Human Support). Internal endpoints return 404 at the gateway: `/search`, `/citations/validate`, `/metrics`, `POST /handoffs`.
- Settings: `services\<name>\.env.docker` (container hostnames, made from `.env.docker.example`); passwords stay in the root `.env`, the JWT private key is mounted read-only from `JWT_PRIVATE_KEY_HOST_PATH`.
- Not in Docker yet: the retention jobs (Windows Task Scheduler); a scheduler container comes later.

---

## 13. Planned, not built yet

| Item | Note |
| --- | --- |
| Audit service | Insert-only audit records, readable only by `auditor`, fed by the outbox events. Until it exists (C2, 29 Nov) the auditor searches P2P's own outbox through P2P `GET /audit/events` (P2P_DESIGN section 13), and no P2P outbox purge may be added |
| RabbitMQ | Container runs in the Docker `full` profile. Still to build: sending outbox events between services, replacing Chat reading replies from Human Support, document processing as a separate worker |
| Object storage (MinIO) | Adapter built (`STORAGE_BACKEND=s3`); the default stays the local folder. Open: MinIO no longer publishes free Docker images, so the image to use must be chosen |
| Nginx gateway | Built for Docker (routing, SSE, internal endpoints blocked). Still to do: rate limits and load balancing across copies |
| Scheduler container | Runs the retention jobs in Docker (today: Windows Task Scheduler, native only) |
| Traces | OpenTelemetry with a trace viewer, and Langfuse for LLM calls. Today `request_id` and `trace.ps1` cover this |
| Alert delivery | Email or chat notifications for Prometheus alerts |
| Separate database user for Human Support | It uses Chat's user in this version |
| Company SSO, department-based access, invoice processing | Later phases |
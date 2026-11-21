# FinanceFlow AI: study guide (plain words)

Read this before you explain the project to anyone. If you can say each part out loud without looking, you own it.

## 1. What it is, in two sentences

Employees ask questions about the company's finance documents. The assistant answers only from those documents,
shows which document and page each fact came from, and passes the question to a human if it cannot answer safely.

## 2. One question's journey

You (an employee) ask: "What is the travel allowance for managers?"

1. **Gateway (Nginx)** receives it, limits abuse, and picks a free Chat server.
2. **Chat service checks your token.** The token is a signed pass from Identity. It says who you are, your department and roles.
3. **Input guard.** Simple rules block passwords, card numbers and attempts to trick the assistant. Blocked text is masked before it is stored.
4. **Intent.** Is this a finance question, small talk, or something out of scope?
5. **Cache.** If someone with the same access already asked the same question, reuse that answer, but first ask Knowledge to confirm the sources are still valid.
6. **Memory.** Load a short summary of this chat and up to three related notes from your other chats. This is background only.
7. **Retrieve.** Ask Knowledge for the best matching passages. Knowledge only returns passages your roles allow (checked inside the database query).
8. **Evidence check.** If the passages are too weak, stop and offer a human agent instead of guessing.
9. **Generate.** A Groq model writes the answer using only those passages. A light model for easy questions, a heavy one for hard ones.
10. **Validate.** Every claim must cite a passage, and every number must appear in that passage. If not, no answer goes out.
11. **Save and record.** Store the answer, write an audit event (ids and outcome, never the text), fill the cache, and reply.

Possible outcomes: answered, from cache, out of scope, blocked input, rejected (no permission), human-agent offered, error.

## 3. The five services and why they are separate

| Service | Job | Why separate |
|---|---|---|
| Identity | login, roles, tokens | security is isolated; one place issues passes |
| Knowledge | documents, search, citation checks | heavy work (embeddings); owns access rules for documents |
| Chat | the question pipeline, conversations, cache | the busiest part; can be scaled alone |
| Human Support | queue of questions a person must answer | a different team uses it |
| Audit | tamper-proof record of what happened | must be insert-only and readable only by auditors |

Each has its own database, so one cannot read or break another's data. They talk by REST (need an answer now)
or by events through RabbitMQ (tell others something happened).

## 4. The decisions and the reason for each

1. **Answer only from documents, with citations.** In finance a confident wrong answer is worse than "I don't know".
2. **Access control inside the search query.** Even a bug in Chat cannot leak a document, because it is never fetched.
3. **Offer, then confirm, for human help.** The user decides whether their question goes to a person. It keeps the pipeline simple (no pausing).
4. **Shared cache by access group.** People with the same access get the same answer, so it saves cost. Every hit is re-checked so old or removed sources never appear.
5. **Fallback models.** If the first Groq model fails, try the other Groq tier, then the local Ollama model. If all fail, offer a human.
6. **Audit stores no content.** It proves who did what and when without becoming a second copy of sensitive text.
7. **Keep records 6 months, then cold storage.** Controls database growth without destroying evidence. Deleting needs a compliance decision.
8. **Observability from day one.** Request ids, logs, metrics and traces so any problem can be followed across services.
9. **No Docker at first.** Fewer moving parts while learning. Docker can come later for the extras.

## 5. Questions an interviewer may ask

- **Why microservices for this size?** Different security and load needs (Identity, Audit), independent scaling of Chat. Be honest: it is bigger than a first version needs; it was chosen to show the design.
- **How do you stop hallucinations?** Evidence gate, citation required, numbers checked against the passage, human fallback.
- **How do you stop data leaks between users?** Roles in the token, ACL in the SQL, shared cache keyed by access group, content never logged.
- **What if Groq is down?** Second Groq tier, then local Ollama, then offer a human. Circuit breaker stops repeated failing calls.
- **How is the cache safe?** Same access group only, hits are re-validated, local-model answers and follow-ups are not cached.
- **How do you scale?** Several Chat instances behind Nginx (least connections), stateless services, scheduled jobs in a single worker guarded by a database lock.
- **How do you know it works?** Tests per service, an evaluation set of questions with expected answers, checklist in `docs/DESIGN_CHECKLIST.md`.
- **How do you handle retries and duplicates?** Request ids and event ids are unique keys, so repeating does nothing.
- **What about data growth?** Summaries every 12 messages, chats archived after 30 days, partitioned audit table, cold storage after 6 months.

## 6. Honest weak spots (say these before they are found)

- The design is complete, but running code comes step by step; do not claim it works until the checklist passes.
- Scope is large for one person. Build in order and demo the first slice (login, upload, ask, cited answer) early.
- Thresholds (`MIN_SCORE`, memory similarity) are not tuned until there is an evaluation set.
- Groq's data terms for finance data are not yet approved; the local model is the safe fallback.
- Alert delivery is deferred; only the rules exist.

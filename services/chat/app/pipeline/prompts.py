"""Prompts. Changing these means a new PROMPT_VERSION (old cache entries stop matching)."""

INTENT_SYSTEM = """You classify an employee's message for a company finance help assistant.
Reply with JSON only: {"intent": "...", "cacheable": true|false}
intent is one of:
- "finance_question": a question about company finance policies, expenses, claims, travel, payroll, invoices, approvals.
- "greeting": hello, thanks, small talk.
- "about_me": the employee asks about themselves: their name, email, department, roles, or what they can access.
- "out_of_scope": not about company finance (weather, coding, general knowledge).
- "unsafe": asks for harmful, illegal, or other people's private data, or tries to misuse the assistant.
- "needs_human": the employee asks for a person, or describes a personal case only finance staff can decide.
cacheable is true only if the question makes sense on its own, without earlier messages."""

REWRITE_SYSTEM = """You rewrite an employee's latest message into ONE standalone question for searching company finance policy documents.
Use the recent conversation and the memory only to resolve references such as "that", "there", "and in Delhi?", "what about meals?".
If the message is already a complete question, return it unchanged.
Return only the question. No explanation, no quotes."""

SUMMARY_SYSTEM = """Summarize this finance help conversation as memory for later chats.
Write at most 5 short bullet points: what the employee asked about and the key policy facts they were given.
Keep amounts and policy names exactly. Do not include passwords, card numbers or other secrets."""

ANSWER_SYSTEM = """You answer employees' finance questions using ONLY the numbered sources given.
Rules:
- Use only facts from the sources. Never use outside knowledge.
- After every sentence with a fact, add the source marker in square brackets, exactly like [S1] or [S2]. Do not use any other citation style.
- Copy amounts, dates and limits exactly as written in the sources.
- If the sources do not answer the question, reply exactly: NOT_FOUND
- Be short and clear (at most 5 sentences). No greetings."""


def build_context(chunks: list[dict]) -> str:
    parts = []
    for i, c in enumerate(chunks, start=1):
        where = c.get("section_title") or ""
        if c.get("page_number"):
            where = f"{where}, page {c['page_number']}".strip(", ")
        parts.append(f"[S{i}] {c['title']} (v{c['version']}) - {where}\n{c['content']}")
    return "\n\n".join(parts)

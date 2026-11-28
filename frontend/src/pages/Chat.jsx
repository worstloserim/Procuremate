import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, call } from "../lib/api.js";
import { readStream } from "../lib/sse.js";
import { actionsFor, isWaitingForSupport, messageToItem } from "../lib/format.js";
import Answer from "../components/Answer.jsx";
import ErrorNote from "../components/ErrorNote.jsx";
import { PURCHASE_PROMPT } from "../lib/home.js";
import { PRODUCT } from "../lib/nav.js";

const SAMPLES = [
  "What is the hotel limit in Mumbai?",
  "And in other cities?",
  "What is the daily meal allowance?",
  "When must I submit expense claims?",
  "What is my name and what can I access?",
  "Can I talk to a finance support person?",
  "I need 2 laptops by next Friday",
  "What is the status of my request?",
];
const POLL_MS = 10000; // while a question is with finance support, reload the chat to fetch the reply

const addToLive = (items, piece) => items.map((i) => (i.kind === "live" ? { ...i, text: i.text + piece } : i));
const withoutLive = (items) => items.filter((i) => i.kind !== "live");

export default function Chat({ query = {} }) {
  const [filter, setFilter] = useState("all");
  const [conversations, setConversations] = useState([]);
  const [current, setCurrent] = useState(null); // { id, status }
  const [items, setItems] = useState([]);
  const [summary, setSummary] = useState(null);
  // U1: Home's "Raise a purchase request" opens the chat with this text in the box (not sent).
  const [question, setQuestion] = useState(query.start === "purchase" ? PURCHASE_PROMPT : "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const endRef = useRef(null);
  const currentId = current?.id;

  const loadConversations = useCallback(async () => {
    try {
      const data = await call("chat", `/v1/conversations?status=${filter}`);
      setConversations(data.conversations);
    } catch (err) {
      setError(err);
    }
  }, [filter]);

  const loadMemory = useCallback(async (id) => {
    try {
      const data = await call("chat", `/v1/conversations/${id}/memory`);
      setSummary(data.summaries.at(-1)?.content ?? null);
    } catch {
      /* memory is background only */
    }
  }, []);

  // Reading the messages also brings in a finance support reply, if one is ready (design 6.4 step 3).
  const loadMessages = useCallback(async (id) => {
    const data = await call("chat", `/v1/conversations/${id}/messages`);
    setCurrent({ id, status: data.status });
    setItems(data.messages.map(messageToItem));
  }, []);

  async function open(id) {
    setError(null);
    try {
      await loadMessages(id);
      loadMemory(id);
    } catch (err) {
      setError(err);
    }
  }

  function newChat() {
    setCurrent(null);
    setItems([]);
    setSummary(null);
    setError(null);
  }

  async function reopen() {
    try {
      await call("chat", `/v1/conversations/${currentId}/reopen`, { method: "POST" });
      await loadMessages(currentId);
      loadConversations();
    } catch (err) {
      setError(err);
    }
  }

  async function ask(text) {
    setBusy(true);
    setError(null);
    setItems((list) => [...list, { kind: "user", text }, { kind: "live", text: "" }]);
    try {
      const response = await call("chat", "/v1/chat/stream", {
        method: "POST", json: { message: text, conversation_id: currentId ?? null }, raw: true,
      });
      let final = null;
      // Only the CHECKED answer is streamed: the backend validates it before the first word (design rule 4).
      await readStream(response, (event) => {
        if (event.type === "started") setCurrent({ id: event.conversation_id, status: "active" });
        else if (event.type === "delta") setItems((list) => addToLive(list, event.text));
        else if (event.type === "answer") final = event;
        else if (event.type === "error") throw new ApiError(event.status, event.message);
      });
      if (!final) throw new Error("The reply was cut off. Please try again.");
      setItems((list) => [...withoutLive(list), { kind: "answer", id: final.message_id, ...final }]);
      loadConversations();
      setTimeout(() => loadMemory(final.conversation_id), 4000); // a summary is made in the background
    } catch (err) {
      setItems(withoutLive);
      setError(err.message ? err : new Error("Chat service is not reachable."));
    } finally {
      setBusy(false);
    }
  }

  function submit(event) {
    event.preventDefault();
    const text = question.trim();
    if (!text || busy) return;
    setQuestion("");
    ask(text);
  }

  useEffect(() => {
    loadConversations();
  }, [loadConversations]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [items]);

  const waiting = isWaitingForSupport(items);
  useEffect(() => {
    if (!currentId || !waiting) return undefined;
    const timer = setInterval(() => loadMessages(currentId).catch(() => {}), POLL_MS);
    return () => clearInterval(timer);
  }, [currentId, waiting, loadMessages]);

  return (
    <div className="chat-page">
      <aside className="side">
        <button className="wide" onClick={newChat}>+ New chat</button>
        <div className="side-head">
          <h3>Chats</h3>
          <select value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Show chats">
            <option value="all">All</option>
            <option value="active">Active</option>
            <option value="archived">Archived</option>
          </select>
        </div>
        {conversations.length === 0 && <p className="muted small">No chats yet.</p>}
        {conversations.map((c) => (
          <button key={c.conversation_id} className={`conv ${c.conversation_id === currentId ? "on" : ""}`}
            onClick={() => open(c.conversation_id)}>
            <span>{c.title}</span>
            <small>{c.messages} messages{c.status === "archived" && <em> · archived</em>}</small>
          </button>
        ))}
        <h3>Memory of this chat</h3>
        <p className="memory">{summary ?? "No summary yet (one is made every 12 messages)."}</p>
      </aside>

      <section className="chat">
        {current?.status === "archived" && (
          <div className="banner">
            This chat is archived. Asking a question reopens it, or{" "}
            <button type="button" className="link" onClick={reopen}>reopen it now</button>.
          </div>
        )}
        <div className="log">
          {items.length === 0 && (
            <div className="empty">
              <b>Hi, I am {PRODUCT}.</b> Ask about company finance policies, or tell me what you need to buy.
              Policy answers come only from documents your roles can read, with their sources.
            </div>
          )}
          {items.map((item, i) => (
            <Item key={item.id ?? `new-${i}`} item={item} actions={busy ? [] : actionsFor(items, i)} onAction={ask}
              onEscalated={() => loadMessages(currentId).catch(setError)} />
          ))}
          {waiting && <div className="muted small">Waiting for finance support · this chat refreshes every 10 seconds.</div>}
          <div ref={endRef} />
        </div>
        <ErrorNote error={error} />
        <div className="chips">
          {SAMPLES.map((s) => (
            <button key={s} type="button" className="ghost small" disabled={busy} onClick={() => ask(s)}>{s}</button>
          ))}
        </div>
        <form className="ask" onSubmit={submit}>
          <textarea value={question} maxLength={4000} placeholder={`Ask ${PRODUCT}…`} aria-label={`Message to ${PRODUCT}`} autoFocus={Boolean(query.start)}
            onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) submit(e); }} />
          <button disabled={busy || !question.trim()}>{busy ? "Working…" : "Ask"}</button>
        </form>
      </section>
    </div>
  );
}

function Item({ item, actions, onAction, onEscalated }) {
  if (item.kind === "user") return <div className="bubble question">{item.text}</div>;
  if (item.kind === "human") {
    return <div className="bubble human"><div className="who">Finance support</div>{item.text}</div>;
  }
  if (item.kind === "live") {
    return (
      <div className="bubble answer live">
        {item.text ? <>{item.text}<span className="caret" /></> : <span className="dots"><i /><i /><i /></span>}
      </div>
    );
  }
  return <Answer answer={item} actions={actions} onAction={onAction} onEscalated={onEscalated} />;
}

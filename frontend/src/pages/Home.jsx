import { useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import { attentionText, deliveryWaiting, greeting, homeCards, openRequests, overduePayments, paymentsDueSoon,
  sourcingWaiting, waitingForMe } from "../lib/home.js";
import { PRODUCT, TAGLINE } from "../lib/nav.js";
import { hashFor } from "../lib/router.js";
import { approvalAmountText, paymentDueText, statusLabel, ticketTone } from "../lib/p2p.js";
import ErrorNote from "../components/ErrorNote.jsx";
import Icon from "../components/Icon.jsx";

const SHOW = 8;   // rows per card; the full list is one click away

/** U1: the first page after sign-in. Role-based cards from existing lists (each loads on its own, so one service
 *  being down only affects its own card). */
export default function Home({ user, name }) {
  const cards = homeCards(user.roles);
  return (
    <div className="page home">
      <section className="hero">
        <p className="tagline">{PRODUCT} · {TAGLINE}</p>
        <h2 className="hello">{greeting(new Date().getHours())}{name ? `, ${name.split(" ")[0]}` : ""}</h2>
        <div className="row">
          <a className="button" href={hashFor("chat")}><Icon name="chat" /> Ask {PRODUCT}</a>
          <a className="button secondary" href={hashFor("chat", null, { start: "purchase" })}>
            <Icon name="cart" /> Raise a purchase request
          </a>
        </div>
      </section>
      <div className="home-grid">
        {cards.includes("agent") && <AgentCards />}
        {cards.includes("approvals") && <ApprovalsCard />}
        {cards.includes("sourcing") && <SourcingCard />}
        {cards.includes("requests") && <DeliveryCard />}
        {cards.includes("requests") && <RequestsCard />}
      </div>
    </div>
  );
}

/** Load a list once; { rows, error } (rows null while loading). */
function useList(service, path, key) {
  const [state, setState] = useState({ rows: null, error: null });
  useEffect(() => {
    let alive = true;
    call(service, path)
      .then((data) => alive && setState({ rows: data[key], error: null }))
      .catch((error) => alive && setState({ rows: [], error }));
    return () => { alive = false; };
  }, [service, path, key]);
  return state;
}

function Card({ title, more, children }) {
  return (
    <section className="card home-card">
      <div className="card-head">
        <h3>{title}</h3>
        {more && <a className="small" href={more}>See all</a>}
      </div>
      {children}
    </section>
  );
}

function Rows({ state, empty, render }) {
  if (state.error) return <ErrorNote error={state.error} />;
  if (state.rows === null) return <p className="muted small">Loading…</p>;
  if (state.rows.length === 0) return <p className="muted small">{empty}</p>;
  return <ul className="home-list">{state.rows.slice(0, SHOW).map(render)}</ul>;
}

function RequestsCard() {
  const state = useList("p2p", "/my/tickets", "tickets");
  const open = { ...state, rows: state.rows && openRequests(state.rows) };
  return (
    <Card title="My open requests" more={hashFor("myrequests")}>
      <Rows state={open} empty={`No open requests. Ask ${PRODUCT} to raise one.`} render={(t) => (
        <li key={t.ticket_number}>
          <a className="mono" href={hashFor("myrequests", t.ticket_number)}>{t.ticket_number}</a>{" "}
          <span className={`pill ${ticketTone(t.status)}`}>{statusLabel(t.status)}</span> {t.item_name}
          {t.latest && <small className="muted">{t.latest.body} · {when(t.latest.created_at)}</small>}
        </li>
      )} />
    </Card>
  );
}

/** P3.1: deliveries the requester still has to confirm. Shown only when something waits. */
function DeliveryCard() {
  const state = useList("p2p", "/my/tickets", "tickets");
  const rows = state.rows && deliveryWaiting(state.rows);
  if (state.error || !rows || rows.length === 0) return null;    // the requests card shows any error
  return (
    <Card title="Please confirm delivery" more={hashFor("myrequests")}>
      <Rows state={{ rows, error: null }} empty="" render={(t) => (
        <li key={t.ticket_number}>
          <a className="mono" href={hashFor("myrequests", t.ticket_number)}>{t.ticket_number}</a> {t.item_name}
          <small className="muted">The vendor has confirmed delivery; tell us if you received it.</small>
        </li>
      )} />
    </Card>
  );
}

function AgentCards() {
  const state = useList("p2p", "/tickets?mine=true", "tickets");
  const waiting = { ...state, rows: state.rows && waitingForMe(state.rows) };
  const ticketRow = (t, extra) => (
    <li key={t.ticket_number}>
      <a className="mono" href={hashFor("p2ptickets", t.ticket_number)}>{t.ticket_number}</a>{" "}
      <span className={`pill ${ticketTone(t.status)}`}>{statusLabel(t.status, "staff")}</span> {t.item_name}
      {extra && <small className="muted">{extra}</small>}
    </li>
  );
  return (
    <>
      <Card title="Waiting for me" more={hashFor("p2ptickets")}>
        <Rows state={waiting} empty="Nothing waits for you." render={(t) => ticketRow(t, attentionText(t.attention))} />
      </Card>
      <Card title="Assigned to me" more={hashFor("p2ptickets")}>
        <Rows state={state} empty="No open tickets are assigned to you." render={(t) => ticketRow(t)} />
      </Card>
      <PaymentCards />
    </>
  );
}

/** P4.1: "Payments due in 3 days" and "Overdue payments" (the agent's own FTs, from the Payments due list). */
function PaymentCards() {
  const state = useList("p2p", "/tickets?payments_due=true&mine=true", "tickets");
  const row = (t) => (
    <li key={t.ticket_number}>
      <a className="mono" href={hashFor("p2ptickets", t.ticket_number)}>{t.ticket_number}</a>{" "}
      <span className="mono small">{t.rt_ticket_number}</span> {t.item_name}
      <small className="muted">{paymentDueText(t)}</small>
    </li>
  );
  return (
    <>
      <Card title="Payments due in 3 days" more={hashFor("p2ptickets")}>
        <Rows state={{ ...state, rows: state.rows && paymentsDueSoon(state.rows) }}
          empty="No payment is due in the next 3 days." render={row} />
      </Card>
      <Card title="Overdue payments" more={hashFor("p2ptickets")}>
        <Rows state={{ ...state, rows: state.rows && overduePayments(state.rows) }}
          empty="No payment is overdue." render={row} />
      </Card>
    </>
  );
}

function ApprovalsCard() {
  const state = useList("p2p", "/approvals?state=pending", "approvals");
  return (
    <Card title="Pending approvals" more={hashFor("approvals")}>
      <Rows state={state} empty="Nothing waits for your approval." render={(a) => (
        <li key={`${a.ticket_number}-${a.round}`}>
          <a className="mono" href={hashFor("approvals", a.ticket_number)}>{a.ticket_number}</a> {a.item_name}
          <small className="muted">{approvalAmountText(a)} · project {a.project_code}</small>
        </li>
      )} />
    </Card>
  );
}

function SourcingCard() {
  const state = useList("p2p", "/tickets?sourcing=true", "tickets");
  const open = { ...state, rows: state.rows && sourcingWaiting(state.rows) };
  return (
    <Card title="Sourcing tickets waiting" more={hashFor("p2ptickets")}>
      <Rows state={open} empty="No sourcing ticket waits for a vendor." render={(t) => (
        <li key={t.ticket_number}>
          <a className="mono" href={hashFor("p2ptickets", t.ticket_number)}>{t.ticket_number}</a> {t.item_name}
          <small className="muted">{t.quantity} {t.unit} · wanted by {t.need_by}</small>
        </li>
      )} />
    </Card>
  );
}

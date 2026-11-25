"""Request agent: the P2P branches of the chat graph (docs/P2P_DESIGN.md sections 4 stages 1-4, 8, 9, 10).

One chat message = one run. The dialog is kept between messages in messages.p2p_step (c0005), never in
LangGraph. The AI only reads facts (p2p_extract); plain code decides every next step and P2P checks everything
again. Amounts, approver names and ticket numbers are always P2P's own text, never written by the model.

Steps (what the bot asked last):
  need_details   item, quantity, need-by date (delivery location optional: P2P uses the company default)
  choose_item    several catalogue items matched: the employee picks one
  confirm_date   the need-by date is earlier than today + the shortest lead time: keep it or choose a later one
  need_codes     estimate shown, project code and task code asked (also after a wrong code or a budget hold)
  need_confirm   approver shown, "send the approval request?"
  raised         the ticket is raised; only an address change in the next message is answered (no change made)
At any step before the ticket the delivery address can be changed (awaiting_address = the bot asked for it).
"""
import logging
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from ff_auth import UserPrincipal

from app.clients.p2p import P2PClient, P2PRefused, P2PUnavailable
from app.llm.provider import AllModelsFailed, LLMClient
from app.pipeline import hinglish, p2p_extract

log = logging.getLogger("chat.p2p")

UNAVAILABLE = "Purchase requests are unavailable right now. Please try again in a few minutes."
STOPPED = "Okay, I have stopped this purchase request. Nothing was sent for approval."
NOT_UNDERSTOOD = "Sorry, I could not read that. "
CANCEL = {"label": "Cancel request", "reply": "Cancel the purchase request"}
RT_NUMBER = re.compile(r"\bRT\d{7}\b", re.IGNORECASE)
STATUS_WORDS = {
    "new": "new", "awaiting_partner_approval": "waiting for partner approval",
    "awaiting_vendor_details": "waiting for vendor details from procurement", "in_progress": "in progress",
    "pending": "pending (waiting for you or the vendor)", "closed": "closed", "cancelled": "cancelled",
}
LATEST_TICKETS = 5
RAISED = "raised"
MAX_ADDRESS = 300            # same field rule as P2P stage 1
RAISED_ADDRESS = "Your request {ticket} is already raised; finance support will update the address on the ticket."
CONFIRM_REPLY = "Yes, send the approval request"
KEEP_DATE_PREFIX = "Keep the date"
LATER_REPLY = "I will choose a later date"
DATE_PLAIN = "Please type a new date (for example 2 Dec) or say keep."
KEEP_OR_LATER = "Keep this date or choose a later one?"


def _same_address(a: str | None, b: str | None) -> bool:
    """Same address when only case, spaces or punctuation differ ("Delhi 110062" = "delhi110062")."""
    key = lambda s: re.sub(r"[\W_]+", "", (s or "").casefold())   # noqa: E731
    return bool(a) and bool(b) and key(a) == key(b)


def _today() -> date:
    """Today's date (one place, so tests can fix it)."""
    return date.today()


def _reply(answer: str, step: dict | None, actions: list[dict] | None = None, *, status: str = "ANSWERED",
           reason: str | None = None) -> dict:
    """A graph update with a fixed answer (respond keeps it). step None = the dialog is finished."""
    if step is not None:
        step = {**step, "actions": actions or []}
    return {"status": status, "reason": reason, "answer": answer, "citations": [], "from_cache": False,
            "model": "p2p", "fixed_answer": True, "p2p_next": step, "actions": actions or []}


def _quantity(value: str | None) -> tuple[str | None, str | None]:
    """(clean quantity, problem). Same rule as P2P: a number > 0 with at most 3 decimals."""
    if value is None:
        return None, None
    try:
        d = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return None, "The quantity must be a number, such as 2."
    if not d.is_finite() or d <= 0:
        return None, "The quantity must be more than 0."
    if d != d.quantize(Decimal("0.001")):
        return None, "The quantity can have at most 3 decimals."
    return format(d.normalize(), "f"), None


def _need_by(value: str | None, today: date) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    try:
        d = date.fromisoformat(value)
    except ValueError:
        return None, "Please give the need-by date as a date, such as 2026-12-31."
    if d < today:
        return None, "The need-by date must be today or later."
    return d.isoformat(), None


class RequestAgent:
    def __init__(self, llm: LLMClient, p2p: P2PClient | None) -> None:
        self.llm, self.p2p = llm, p2p

    # ------------------------------------------------------------ new purchase / open step
    async def purchase(self, principal: UserPrincipal, message: str, open_step: dict | None,
                       today: date | None = None, *, history: list[dict] | None = None,
                       summary: str | None = None) -> dict:
        today = today or _today()
        if self.p2p is None:
            return _reply(UNAVAILABLE, None, status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")
        draft = dict(open_step or {})
        draft.setdefault("request_id", f"chat-{uuid.uuid4()}")
        step = draft.get("step")
        facts = self._button(draft, message)                # a button reply needs no model call (fix D5)
        in_dialog = bool(open_step) and step != RAISED
        if facts is None and in_dialog and hinglish.asks_status(message):
            return await self._status_in_dialog(principal, draft, message)   # bug G: no model call
        if facts is None and step == "confirm_date":
            facts = self._date_reply(draft, message, today)   # a date / later / keep reply: no model call (bug E)
            if facts is not None and hinglish.asks_delivery_time(message):
                facts = facts.model_copy(update={"asks_delivery_time": True})   # "30 tk mil jyga?" (P1.6)
        if facts is None:
            try:
                facts = await p2p_extract.extract(self.llm, message, step=step, options=draft.get("options"),
                                                  today=today, draft=open_step, history=history, summary=summary)
            except AllModelsFailed:
                return {"status": "SERVICE_ERROR", "reason": "LLM_UNAVAILABLE", "p2p_next": open_step}
            if facts is None:                               # did not parse twice: ask the same question again
                return self._ask_again(draft)
            facts = self._fill_gaps(facts, message, today, step)
        if in_dialog and facts.intent == "status":
            return await self._status_in_dialog(principal, draft, message)
        result = await self._decide(principal, draft, open_step, facts, message, today)
        return self._with_delivery_time(result, draft, facts, today)

    async def _decide(self, principal: UserPrincipal, draft: dict, open_step: dict | None, facts, message: str,
                      today: date) -> dict:
        step = draft.get("step")
        if step == RAISED:                                  # the ticket exists: only an address change is answered
            if facts.intent == "change_address" or facts.delivery_location:
                return _reply(RAISED_ADDRESS.format(ticket=draft.get("ticket_number") or "request"), None)
            return {"p2p_left": True, "p2p_step": None}
        if open_step and facts.intent == "cancel":
            log.info("p2p_request_stopped", extra={"step": step})
            return _reply(STOPPED, None)
        address_change, address = self._address_change(draft, facts, message, bool(open_step))
        if open_step and facts.intent == "other" and not address_change:
            if facts.asks_delivery_time:                    # only "when will it come?": answer it, keep the step
                question, actions = self._question(draft)
                return _reply(question, draft, actions)     # the delivery time is put in front below
            return {"p2p_left": True, "p2p_step": None}     # the message goes the normal way
        try:
            if step in ("need_codes", "need_confirm"):     # bug F: a later or new date reopens the date
                reopened = await self._reopen_date(principal, draft, facts, message, today)
                if reopened is not None:
                    return reopened
            if address_change:
                return await self._change_address(principal, draft, address)
            if step == "need_confirm":
                return await self._at_confirm(principal, draft, facts)
            if step == "need_codes":
                return await self._at_codes(principal, draft, facts)
            return await self._at_details(principal, draft, facts, message, today)
        except P2PUnavailable as error:
            log.warning("p2p_unavailable", extra={"error": str(error)})
            return _reply(UNAVAILABLE, open_step, (open_step or {}).get("actions"),
                          status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")

    # ------------------------------------------------------------ fixes D2, D4, D5
    @staticmethod
    def _button(draft: dict, message: str):
        """Facts for a button reply of the open step, without a model call; None for any other message."""
        if not draft.get("step"):
            return None
        text = " ".join(message.split())
        Facts = p2p_extract.PurchaseFacts
        if text == CANCEL["reply"]:
            return Facts(intent="cancel")
        if text == CONFIRM_REPLY and draft.get("step") == "need_confirm":
            return Facts(intent="confirm")
        if draft.get("step") == "confirm_date" and text.startswith(KEEP_DATE_PREFIX):
            return Facts(intent="confirm")
        if any(text == a.get("reply") for a in draft.get("actions") or []):
            return Facts(intent="continue")   # an item choice (its code is in the text) or "choose a later date"
        return None

    @staticmethod
    def _date_reply(draft: dict, message: str, today: date):
        """confirm_date replies read by code, in the owner's order: a readable date, later words, keep words.
        None -> the model reads the reply."""
        Facts = p2p_extract.PurchaseFacts
        found = hinglish.need_by_date(message, today)
        if found and found.isoformat() != draft.get("need_by"):
            return Facts(need_by=found.isoformat())
        choice = hinglish.date_choice(message)
        if choice == "later":
            return Facts(intent="continue")             # _at_confirm_date sees the later words and asks for the date
        if choice == "keep":
            return Facts(intent="confirm")
        return None

    @staticmethod
    def _fill_gaps(facts, message: str, today: date, step: str | None = None):
        """Plain-code fallbacks for what the model missed (Hinglish dates, delivery-time questions), and the rule
        that purchase facts always mean the purchase goes on (a mixed message is never "other").
        Once the date is settled (need_codes, need_confirm) only explicit dates count ("30 tk", "2 Dec")."""
        updates = {}
        relative = step not in ("need_codes", "need_confirm")
        weekday = hinglish.weekday_date(message, today) if relative else None
        if weekday and facts.need_by != weekday.isoformat():
            # owner decision 25 Nov: "this/iss Friday" = the coming one, "next/agle Friday" = next calendar week.
            # The prompt has the same dates; if the model still reads it differently, the fixed rule wins.
            updates["need_by"] = weekday.isoformat()
        elif not facts.need_by:
            found = hinglish.need_by_date(message, today, relative=relative)
            if found:
                updates["need_by"] = found.isoformat()
        if not facts.asks_delivery_time and hinglish.asks_delivery_time(message):
            updates["asks_delivery_time"] = True
        facts = facts.model_copy(update=updates) if updates else facts
        if facts.intent == "other" and facts.has_facts():
            facts = facts.model_copy(update={"intent": "continue"})
        return facts

    @staticmethod
    def _lead_text(lead: dict | None) -> str | None:
        if not lead or lead.get("min") is None:
            return None
        days = f"{lead['min']}" if lead["min"] == lead["max"] else f"{lead['min']} to {lead['max']}"
        return f"{days} days"

    @staticmethod
    def _asked_date(facts, today: date) -> date | None:
        """The date in a "will it arrive by X?" question (already read by the model or hinglish), today or later."""
        try:
            asked = date.fromisoformat(facts.need_by) if facts.need_by else None
        except ValueError:
            return None
        return asked if asked and asked >= today else None

    def _verdict(self, asked: date, step: dict, today: date) -> str:
        """P1.6: a direct answer first, against the lead time of the chosen item's vendors (same rule as the
        lead-time warning, _lead_level; three levels, owner decision 25 Nov). No model call."""
        if not step.get("item_code"):
            return "The delivery time is known once the item is clear."
        lead = step.get("lead_time_days")
        when = hinglish.readable_date(asked, today)
        level = self._lead_level(asked, lead, today)
        if level is None:
            return f"No usual delivery time is on record for this item yet, so I cannot say whether {when} works."
        days = self._lead_text(lead)
        return {"too_soon": f"{when} is too soon: usual delivery is {days}.",
                "tight": f"{when} might be tight: usual delivery is {days}.",
                "ok": f"{when} should work: usual delivery is {days}."}[level]

    def _with_delivery_time(self, result: dict, draft: dict, facts, today: date) -> dict:
        """A side question about the delivery time is answered from P2P's lead time, in front of the reply.
        P1.6: a question with a date ("30 tk mil jyga?") gets a verdict first; at the lead-time warning the
        warning's first sentence would only repeat it, so only its question and buttons follow."""
        if not (facts.asks_delivery_time and result.get("fixed_answer") and result.get("answer")):
            return result
        step = {**draft, **(result.get("p2p_next") or {})}
        asked = self._asked_date(facts, today)
        if asked:
            answer = result["answer"]
            if step.get("step") == "confirm_date" and step.get("need_by"):
                warning, _ = self._date_warning(step)
                answer = answer.replace(warning, KEEP_OR_LATER)
            return {**result, "answer": f"{self._verdict(asked, step, today)} {answer}"}
        if step.get("step") == "confirm_date":          # the warning already says how long delivery takes
            return result
        lead = self._lead_text(step.get("lead_time_days") or draft.get("lead_time_days"))
        note = (f"Usual delivery takes {lead} after the order is placed." if lead else
                "The delivery time is known once the item and its vendors are clear.")
        return {**result, "answer": f"{note} {result['answer']}"}

    # ------------------------------------------------------------ bugs F and G
    async def _status_in_dialog(self, principal: UserPrincipal, draft: dict, message: str) -> dict:
        """Bug G: the normal status answer, then one short line with the open question. Step, slots and buttons
        stay as they are."""
        status = await self.status(principal, message, in_dialog=True)
        question, actions = self._question(draft, short=True)
        return _reply(f"{status['answer']}\n\nBack to your new request: {question}", draft, actions,
                      status=status["status"], reason=status.get("reason"))

    async def _reopen_date(self, principal: UserPrincipal, draft: dict, facts, message: str,
                           today: date) -> dict | None:
        """Bug F: in need_codes / need_confirm a later reply (with a date word) or a new date reopens the date.
        The codes given so far are kept and checked again after the new estimate. The new estimate needs a new
        P2P requisition (P2P returns the same one for the same request_id); the old one stays an unsubmitted
        draft (owner decision; cleanup rule open in CLAUDE.md)."""
        new_date = facts.need_by if facts.need_by and facts.need_by != draft.get("need_by") else None
        if not new_date and not hinglish.wants_later_date(message):
            return None
        pending = {"project_code": facts.project_code or draft.get("project_code"),
                   "task_code": facts.task_code or draft.get("task_code")}
        if pending["project_code"] or pending["task_code"]:
            draft["pending_codes"] = pending
        draft.update(step="need_details", request_id=f"chat-{uuid.uuid4()}", requisition_id=None,
                     project_code=None, task_code=None, wrong_code=None, date_ok=None, date_unclear=0)
        log.info("p2p_date_reopened", extra={"new_date": bool(new_date)})
        if not new_date:
            draft["need_by"] = None
            return _reply("Please tell me the new need-by date.", draft, [CANCEL])
        draft["need_by"] = None                       # _at_details checks the new date like any other
        return await self._at_details(principal, draft, p2p_extract.PurchaseFacts(need_by=new_date), message, today)

    @staticmethod
    def _date_actions(draft: dict) -> list[dict]:
        """Every confirm_date reply carries these buttons (bug E1)."""
        need_by = draft["need_by"]
        return [{"label": f"Keep {need_by}", "reply": f"{KEEP_DATE_PREFIX} {need_by}"},
                {"label": "Choose a later date", "reply": LATER_REPLY}, CANCEL]

    def _date_warning(self, draft: dict) -> tuple[str, list[dict]]:
        """Fix D3: a warning only, the requester may keep the date. Shown once, when the step starts."""
        text = (f"Usual delivery takes {self._lead_text(draft.get('lead_time_days'))}; {draft['need_by']} may be "
                f"too soon. {KEEP_OR_LATER}")
        return text, self._date_actions(draft)

    def _date_reask(self, draft: dict) -> tuple[str, list[dict]]:
        """The date question asked again, in other words than the warning (never the same text twice)."""
        text = (f"{draft['need_by']} may be too soon (usual delivery {self._lead_text(draft.get('lead_time_days'))}). "
                "Keep it, or type a later date?")
        return text, self._date_actions(draft)

    def _date_unclear(self, draft: dict) -> dict:
        """Replies that say nothing usable: the short re-ask, then the plain question, taking turns."""
        count = int(draft.get("date_unclear") or 0)
        draft["date_unclear"] = count + 1
        if count % 2 == 0:
            text, actions = self._date_reask(draft)
            return _reply("I did not catch that. " + text, draft, actions)
        return _reply(DATE_PLAIN, draft, self._date_actions(draft))

    async def _at_confirm_date(self, principal: UserPrincipal, draft: dict, facts, message: str) -> dict | None:
        """Bug E2. A reply to the lead-time warning. Returns a reply, or None when the normal flow goes on with a
        new date (facts.need_by) or the kept date (date_ok)."""
        new_date = facts.need_by if facts.need_by and facts.need_by != draft.get("need_by") else None
        text = " ".join(message.split())
        if not new_date and (text == LATER_REPLY or hinglish.date_choice(message) == "later"):
            draft.update(step="need_details", need_by=None, date_ok=None, date_unclear=0)
            return _reply("Please tell me the new need-by date.", draft, [CANCEL])
        if new_date or facts.intent == "confirm":
            if not new_date:
                draft["date_ok"] = draft.get("need_by")   # keep: a warning only, the requester decides
            draft.update(step="need_details", date_unclear=0)
            return None
        notes = []
        if facts.project_code or facts.task_code:          # checked with P2P right after the estimate
            draft["pending_codes"] = {"project_code": facts.project_code or (draft.get("pending_codes") or {})
                                      .get("project_code"),
                                      "task_code": facts.task_code or (draft.get("pending_codes") or {})
                                      .get("task_code")}
            codes = " / ".join(c for c in draft["pending_codes"].values() if c)
            notes.append(f"Noted {codes}; I will check the codes right after the date is settled.")
        quantity, _ = _quantity(facts.quantity)
        if quantity and quantity != draft.get("quantity"):
            draft["quantity"] = quantity
            notes.append(f"Quantity updated to {quantity}.")
        if facts.asks_delivery_time:
            notes.append(f"Usual delivery takes {self._lead_text(draft.get('lead_time_days'))} after the order "
                         "is placed.")
        if not notes:
            return self._date_unclear(draft)
        draft["date_unclear"] = 0
        question, actions = self._date_reask(draft)
        return _reply(" ".join(notes + [question]), draft, actions)

    @staticmethod
    def _lead_level(need_by: date, lead: dict | None, today: date) -> str | None:
        """The one rule for the warning and the verdict, from the vendors' usual lead time (min, max):
          too_soon  need_by < today + min            (warning + Keep / Later buttons, fix D3)
          tight     today + min <= need_by < today + max   (verdict only, the flow goes on)
          ok        need_by >= today + max
        None = no lead time is known."""
        if not lead or lead.get("min") is None:
            return None
        low = int(lead["min"])
        high = int(lead["max"]) if lead.get("max") is not None else low
        if need_by < today + timedelta(days=low):
            return "too_soon"
        if need_by < today + timedelta(days=high):
            return "tight"
        return "ok"

    def _too_soon(self, draft: dict, today: date) -> bool:
        if draft.get("date_ok") == draft.get("need_by"):   # the requester kept the date: warn once only
            return False
        level = self._lead_level(date.fromisoformat(draft["need_by"]), draft.get("lead_time_days"), today)
        return level == "too_soon"

    def _question(self, draft: dict, short: bool = False) -> tuple[str, list[dict]]:
        """The question of the current step and its buttons (asked again after an address change).
        short=True: one line only (after a status answer)."""
        if short and draft.get("step") in (None, "need_details") and not draft.get("awaiting_address"):
            return self._details_question(draft, short=True), [CANCEL]
        step = draft.get("step")
        if draft.get("awaiting_address"):
            return "Please share the new delivery address.", [CANCEL]
        if step == "confirm_date":
            return self._date_reask(draft)                # after an address change etc.: not the full warning
        if step == "need_confirm":
            return "Shall I send the approval request?", self._confirm_actions()
        if step == "need_codes":
            return "Please give the project code and task code.", [CANCEL]
        if step == "choose_item":
            return "Please pick one of the items.", self._item_actions(draft)
        return self._details_question(draft), [CANCEL] if step else []

    def _ask_again(self, draft: dict) -> dict:
        question, actions = self._question(draft)
        if not draft.get("step"):
            draft = {**draft, "step": "need_details"}
        return _reply(NOT_UNDERSTOOD + question, draft, actions)

    # ------------------------------------------------------------ delivery address (any step before the ticket)
    @staticmethod
    def _address_change(draft: dict, facts, message: str, is_open: bool) -> tuple[bool, str | None]:
        """(is this an address change, the new address or None). Before the ticket is raised the requester can
        change the delivery address at any open step (P1.5 fix B)."""
        if not is_open:
            return False, None
        if (facts.project_code or facts.task_code) and draft.get("step") in ("need_codes", "need_confirm"):
            return False, None                     # fix D6: a message with codes is about the codes
        current = draft.get("delivery_location")
        new = facts.delivery_location if facts.delivery_location and not _same_address(
            facts.delivery_location, current) else None   # an address copied from the slot is not new
        if draft.get("awaiting_address"):          # the bot asked for the address: this message is the address
            if new:
                return True, new
            if facts.intent == "other":
                return False, None
            return True, message
        if facts.intent != "change_address":
            return False, None
        if facts.delivery_location and not new:    # the same address again: nothing to change (no call, no event)
            return False, None
        return True, new                           # None -> the bot asks for the new address

    async def _change_address(self, principal: UserPrincipal, draft: dict, address: str | None) -> dict:
        address = " ".join((address or "").split())
        if not address:
            draft["awaiting_address"] = True
            return _reply("Please share the new delivery address.", draft, [CANCEL])
        if len(address) > MAX_ADDRESS:
            draft["awaiting_address"] = True
            return _reply(f"The delivery address can have at most {MAX_ADDRESS} characters. Please share it again.",
                          draft, [CANCEL])
        draft.pop("awaiting_address", None)
        if draft.get("requisition_id"):            # after the estimate the request exists in P2P: change it there
            try:
                answer = await self.p2p.change_delivery(principal.token, draft["requisition_id"], address)
            except P2PRefused as error:
                if error.code == "already_submitted":
                    return _reply(RAISED_ADDRESS.format(ticket=draft.get("ticket_number") or "request"), None)
                if error.code == "invalid_fields":
                    draft["awaiting_address"] = True
                    return _reply("That address is not valid. Please share the new delivery address.", draft, [CANCEL])
                return self._refused(error)
            address = answer.get("delivery_location") or address
        draft["delivery_location"] = address       # before the estimate it is only a slot
        log.info("p2p_address_changed", extra={"step": draft.get("step")})   # never the address itself
        question, actions = self._question(draft)
        return _reply(f"Delivery address updated to {address}. {question}", draft, actions)

    # ------------------------------------------------------------ stage 1: item, quantity, date
    @staticmethod
    def _item_actions(draft: dict) -> list[dict]:
        return [{"label": f"{o['name']} ({o['item_code']})", "reply": f"{o['name']} ({o['item_code']})"}
                for o in draft.get("options") or []] + [CANCEL]

    @staticmethod
    def _details_question(draft: dict, short: bool = False) -> str:
        missing = [name for key, name in (("item_code", "the item"), ("quantity", "the quantity"),
                                          ("need_by", "the need-by date")) if not draft.get(key)]
        if not missing:                               # e.g. the date was reopened and is filled again
            return "Please tell me the need-by date."
        text = "Please tell me " + ", ".join(missing[:-1]) + (" and " if len(missing) > 1 else "") + missing[-1] + "."
        if not draft.get("delivery_location") and not short:
            text += " You can also give a delivery location; otherwise the company's default address is used."
        return text

    def _chosen(self, draft: dict, facts, message: str) -> dict | None:
        options = draft.get("options") or []
        upper = message.upper()
        for option in options:                       # the button reply names the item code: no guessing
            if option["item_code"].upper() in upper:
                return option
        if facts.choice and 1 <= facts.choice <= len(options):
            return options[facts.choice - 1]
        return None

    async def _at_details(self, principal: UserPrincipal, draft: dict, facts, message: str, today: date) -> dict:
        token, problems = principal.token, []
        if draft.get("step") == "confirm_date":          # fix D3 / bug E2: a reply to the lead-time warning
            handled = await self._at_confirm_date(principal, draft, facts, message)
            if handled is not None:
                return handled
        if draft.get("step") == "choose_item":
            chosen = self._chosen(draft, facts, message)
            if chosen:
                draft.update(item_code=chosen["item_code"], item_name=chosen["name"], options=None,
                             lead_time_days=chosen.get("lead_time_days"))
        quantity, problem = _quantity(facts.quantity)
        problems += [problem] if problem else []
        need_by, problem = _need_by(facts.need_by, today)
        problems += [problem] if problem else []
        draft.update({k: v for k, v in (("quantity", quantity), ("need_by", need_by),
                                        ("delivery_location", facts.delivery_location)) if v})

        if facts.item and not draft.get("item_code"):    # catalogue match: the item must exist (section 9)
            items = await self.p2p.search_items(token, facts.item[:100]) if len(facts.item) >= 2 else []
            if not items:
                problems.append(f"I could not find \"{facts.item}\" in the catalogue. "
                                "Please describe the item in other words.")
            elif len(items) == 1:
                draft.update(item_code=items[0]["item_code"], item_name=items[0]["name"], options=None,
                             lead_time_days=items[0].get("lead_time_days"))
            else:
                draft.update(step="choose_item", options=[{"item_code": i["item_code"], "name": i["name"],
                                                           "unit": i.get("unit"),
                                                           "lead_time_days": i.get("lead_time_days")}
                                                          for i in items])
                text = " ".join(problems + [f"I found {len(items)} items for \"{facts.item}\". Which one do you need?"])
                return _reply(text, draft, self._item_actions(draft))
        if draft.get("step") == "choose_item" and not draft.get("item_code"):
            return _reply(" ".join(problems + ["Please pick one of the items."]), draft, self._item_actions(draft))

        if not (draft.get("item_code") and draft.get("quantity") and draft.get("need_by")):
            draft["step"] = "need_details"
            return _reply(" ".join(problems + [self._details_question(draft)]), draft, [CANCEL])
        if self._too_soon(draft, today):                 # fix D3: warning only, the requester decides
            draft["step"] = "confirm_date"
            text, actions = self._date_warning(draft)
            return _reply(" ".join(problems + [text]), draft, actions)
        return await self._estimate(principal, draft)

    async def _estimate(self, principal: UserPrincipal, draft: dict) -> dict:
        try:
            answer = await self.p2p.estimate(
                principal.token, request_id=draft["request_id"], item_code=draft["item_code"],
                quantity=draft["quantity"], need_by=draft["need_by"],
                delivery_location=draft.get("delivery_location"))
        except P2PRefused as error:
            if error.code == "no_reporting_partner" or error.code == "requester_not_active":
                return _reply(error.message, None)
            if error.code in ("item_not_found", "item_inactive"):
                draft.update(item_code=None, item_name=None, step="need_details")
            elif error.code == "invalid_fields":
                bad = [e.get("field") for e in error.details.get("errors", [])]
                for field in bad:
                    draft.pop(field, None)
                draft["step"] = "need_details"
                text = "; ".join(f"{e.get('field', '').replace('_', ' ')} {e.get('message')}"
                                 for e in error.details.get("errors", []))
                return _reply(f"Please check: {text}. {self._details_question(draft)}", draft, [CANCEL])
            else:
                draft["step"] = "need_details"
            return _reply(f"{error.message} {self._details_question(draft)}", draft, [CANCEL])
        draft.update(step="need_codes", requisition_id=answer["requisition_id"],
                     delivery_location=answer.get("delivery_location"), options=None)
        lead = (answer.get("estimate") or {}).get("lead_time_days")
        if lead:
            draft["lead_time_days"] = lead               # P2P's own figure from the saved estimate
        text = answer["text"] + f"\n\nDelivery to: {answer.get('delivery_location')}. Need by: {answer['need_by']}."
        pending = draft.pop("pending_codes", None)
        if pending and (pending.get("project_code") or pending.get("task_code")):
            # codes given while the date was open (bug E2): checked now, right after the estimate (stage order kept)
            codes = await self._at_codes(principal, draft, p2p_extract.PurchaseFacts(**pending))
            return {**codes, "answer": f"{text}\n\n{codes['answer']}"}
        return _reply(text, draft, [CANCEL])

    # ------------------------------------------------------------ stages 2 and 3: codes, approver, budget
    @staticmethod
    def _confirm_actions() -> list[dict]:
        return [{"label": "Yes, send for approval", "reply": CONFIRM_REPLY}, CANCEL]

    async def _at_codes(self, principal: UserPrincipal, draft: dict, facts) -> dict:
        if facts.intent == "insist" and draft.get("wrong_code"):
            # Section 6: the requester insists the code is right -> offer finance support (existing escalation)
            return {**_reply("", draft, [CANCEL], status="NEEDS_HUMAN", reason="P2P_CODE_DISPUTED"),
                    "fixed_answer": False}
        project = (facts.project_code or draft.get("project_code") or "").strip().upper() or None
        task = (facts.task_code or draft.get("task_code") or "").strip().upper() or None
        draft.update(project_code=project, task_code=task)
        if not (project and task):
            missing = " and ".join(n for v, n in ((project, "project code"), (task, "task code")) if not v)
            return _reply(f"Please give the {missing}.", draft, [CANCEL])
        try:
            answer = await self.p2p.codes(principal.token, draft["requisition_id"], project, task)
        except P2PRefused as error:
            if error.code == "wrong_code":           # P2P says exactly which code is wrong (stage 2)
                which = error.details.get("which")
                draft.update(wrong_code=which or True, **{f"{which}_code": None} if which in ("project", "task")
                             else {})
                return _reply(error.message + " Please give the correct code. If you are sure it is right, "
                                              "say so and I can connect you with finance support.", draft, [CANCEL])
            return self._refused(error)
        draft["wrong_code"] = None
        if answer.get("status") == "on_hold_budget":  # stage 3: no figures for the requester; codes again later
            return _reply(answer["text"] + " You can give the codes again once funds are arranged.", draft, [CANCEL])
        draft["step"] = "need_confirm"
        return _reply(answer["text"], draft, self._confirm_actions())

    # ------------------------------------------------------------ stage 4: raise the RT ticket
    async def _at_confirm(self, principal: UserPrincipal, draft: dict, facts) -> dict:
        if facts.project_code or facts.task_code:    # changed codes: check again first
            draft.update(step="need_codes", project_code=None, task_code=None)
            return await self._at_codes(principal, draft, facts)
        if facts.intent != "confirm":
            return _reply("Shall I send the approval request? Reply yes, or cancel.", draft, self._confirm_actions())
        try:
            answer = await self.p2p.confirm(principal.token, draft["requisition_id"])
        except P2PRefused as error:
            if error.code in ("budget_short", "on_hold_budget", "codes_needed", "wrong_code"):
                draft.update(step="need_codes", project_code=None, task_code=None)
                return _reply(error.message, draft, [CANCEL])
            return self._refused(error)
        log.info("p2p_ticket_raised", extra={"new_ticket": answer.get("created")})  # "created" is a LogRecord field
        # Step "raised" (no buttons): only an address change in the next message gets an answer about this
        # ticket; anything else goes the normal way.
        raised = {"step": RAISED, "request_id": draft["request_id"], "requisition_id": draft["requisition_id"],
                  "ticket_number": answer.get("ticket_number")}
        return _reply(answer["text"] + " You can follow it under My requests, or ask me for its status.", raised)

    @staticmethod
    def _refused(error: P2PRefused) -> dict:
        """Any other refusal (request not found, already submitted...): P2P's message, the dialog ends."""
        log.info("p2p_refused", extra={"code": error.code})
        return _reply(error.message, None)

    # ------------------------------------------------------------ "what is the status of my request?"
    async def status(self, principal: UserPrincipal, question: str, in_dialog: bool = False) -> dict:
        if self.p2p is None:
            return _reply(UNAVAILABLE, None, status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")
        try:
            tickets = await self.p2p.my_tickets(principal.token)
        except (P2PUnavailable, P2PRefused):
            return _reply(UNAVAILABLE, None, status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")
        asked = {m.upper() for m in RT_NUMBER.findall(question)}
        if asked:
            found = [t for t in tickets if t["ticket_number"] in asked]
            if not found:
                return _reply(f"I could not find {', '.join(sorted(asked))} among your purchase requests.", None)
            tickets = found
        if not tickets:
            if in_dialog:
                return _reply("You have no raised purchase requests yet; the one we are working on is not raised "
                              "yet.", None)
            return _reply("You have no purchase requests yet. You can start one by telling me what you need.", None)
        lines = []
        for t in tickets[:LATEST_TICKETS]:
            line = (f"{t['ticket_number']}: {t['quantity']} {t.get('unit') or ''} {t['item_name']}".replace("  ", " ")
                    + f", {STATUS_WORDS.get(t['status'], t['status'])}.")
            notes = t.get("customer_notes") or []
            if notes:
                line += f" Latest update: {notes[-1]['body']}"
            lines.append("- " + line)
        more = f"\nYou have {len(tickets)} requests; all are on the My requests page." \
            if len(tickets) > LATEST_TICKETS else ""
        return _reply("Your purchase requests:\n" + "\n".join(lines) + more, None)

    # ------------------------------------------------------------ "which projects are running under me?"
    async def projects(self, principal: UserPrincipal) -> dict:
        if not principal.has_any_role("partner"):
            return _reply("This list is for partners: it shows the projects a partner owns. To buy something "
                          "for a project, ask the partner who owns it for the project and task code.", None)
        if self.p2p is None:
            return _reply(UNAVAILABLE, None, status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")
        try:
            projects = await self.p2p.my_projects(principal.token)
        except (P2PUnavailable, P2PRefused):
            return _reply(UNAVAILABLE, None, status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")
        if not projects:
            return _reply("No projects are recorded with you as the owner.", None)
        lines = []
        for p in projects:
            tasks = ", ".join(f"{t['task_code']}{'' if t['status'] == 'active' else ' (closed)'}"
                              for t in p.get("tasks") or []) or "no tasks"
            lines.append(f"- {p['project_code']} {p['name']} ({p['status']}). Tasks: {tasks}")
        return _reply(f"You own {len(projects)} project{'s' if len(projects) != 1 else ''}:\n" + "\n".join(lines),
                      None)

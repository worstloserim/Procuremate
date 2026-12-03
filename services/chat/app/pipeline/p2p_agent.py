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
  P1.7 (items that are not in the catalogue, owner decisions 25 and 26 Nov):
  offer_sourcing the item was not found: "Ask procurement" / "Describe again" (only a button or a clear yes
                 starts sourcing, so a typo never raises a ticket)
  need_spec      item name, specification, quantity, wanted date (no estimate, no verdict, no promised date);
                 then need_codes and need_confirm as above, and the RT goes to procurement
  confirm_cost   after a status answer: "Send for approval" / "Cancel request" for a cost procurement found
At any step before the ticket the delivery address can be changed (awaiting_address = the bot asked for it).
"""
import logging
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from ff_auth import UserPrincipal

from app import texts
from app.clients.p2p import P2PClient, P2PRefused, P2PUnavailable
from app.llm.provider import AllModelsFailed, LLMClient
from app.pipeline import hinglish, p2p_extract
from app.pipeline import p2p_texts as T

log = logging.getLogger("chat.p2p")
say = texts.say

# The English texts, kept as names for tests and readers; replies use say(key) in the message's language
# (app/texts.py, owner decisions 2 Dec).
UNAVAILABLE = say("p.unavailable", lang="en")
STOPPED = say("p.stopped", lang="en")
NOT_UNDERSTOOD = say("p.not_understood", lang="en")
CANCEL = {"label": "Cancel request", "reply": "Cancel the purchase request"}
RT_NUMBER = re.compile(r"\bRT\d{7}\b", re.IGNORECASE)
LATEST_TICKETS = 5
RAISED = "raised"
MAX_ADDRESS = 300            # same field rule as P2P stage 1
RAISED_ADDRESS = texts.TEXTS["p.raised_address"]["en"]
CONFIRM_REPLY = "Yes, send the approval request"
GO_AHEAD = "go_ahead_now"      # P2.4 fix B: set for one message only (purchase() removes it from the saved step)
NOTHING_SENT = say("p.nothing_sent", lang="en")
KEEP_DATE_PREFIX = "Keep the date"
LATER_REPLY = "I will choose a later date"
DATE_PLAIN = say("p.date_plain", lang="en")
KEEP_OR_LATER = say("p.keep_or_later", lang="en")
# P1.7: items that are not in the catalogue (owner decisions 25 and 26 Nov)
ASK_PROCUREMENT = {"label": "Ask procurement", "reply": "Ask procurement to source it"}
DESCRIBE_AGAIN = {"label": "Describe again", "reply": "I will describe it again"}
SOURCING_CONFIRM_REPLY = "Yes, send it to procurement"
CLEAR_YES = re.compile(r"^(yes|yes please|yeah|yep|y|ok|okay|sure|haan|haa|ha|han|ji|ji haan|haan ji|kar do|"
                       r"haan kar do|ask procurement|please ask procurement)[\s.!]*$", re.IGNORECASE)
# P1.7 manual test fix 4: a yes word together with procurement / source is a clear yes too
YES_WORD = re.compile(r"\b(yes|yeah|yep|ok|okay|sure|haan|haa|han|ha|ji|please|ask|kar do|bhej do|mangwa\w*)\b",
                      re.IGNORECASE)
SOURCING_WORD = re.compile(r"\b(procurement|source|sourcing|mangwa\w*)\b", re.IGNORECASE)
# Second manual-test round: a reply that starts with one of these and has no new item words is a yes
STARTS_WITH_YES = re.compile(r"^\W*(yes|ha|haan|haa|han|ok|okay|sure|ji|theek hai|thik hai|theek h|thik h)\b",
                             re.IGNORECASE)
# Words of a yes reply that never name an item: "yes,usne puch lo", "haan unse pooch lo", "ok kar do"
YES_FILLER = {
    "yes", "ha", "haan", "haa", "han", "ok", "okay", "sure", "ji", "theek", "thik", "hai", "h", "usne", "unse",
    "unko", "usse", "inse", "inko", "puch", "puchh", "pooch", "poochh", "puchlo", "poochlo", "puchna", "lo", "le",
    "lijiye", "lena", "kar", "karo", "kardo", "do", "de", "dijiye", "dena", "bhej", "bhejo", "go", "ahead", "please",
    "pls", "them", "him", "her", "it", "team", "procurement", "source", "ask", "chalo", "chalega", "sahi", "fine",
    "alright", "right", "thanks", "thank", "you", "bas", "wahi", "vahi"}
# Words that never name an item ("20 dec tk chahiye aur ye h code"): a reply made only of these is not a new item
ITEM_FILLER = {
    "tk", "tak", "tarik", "tarikh", "tareekh", "chahiye", "chaiye", "chahie", "mujhe", "muje", "aur", "ye", "yeh",
    "h", "hai", "he", "code", "codes", "project", "task", "lo", "le", "do", "de", "dena", "ka", "ki", "ke", "se",
    "ko", "me", "mein", "m", "by", "till", "until", "before", "need", "needs", "want", "i", "it", "the", "a", "an",
    "and", "is", "are", "please", "pls", "btaya", "bataya", "toh", "to", "to", "na", "bhi", "only", "same", "wahi",
    "vahi", "hi", "piece", "pieces", "pcs", "nos", "units", "unit", "each", "qty", "quantity", "kal", "parso",
    "agle", "next", "this", "iss", "is", "hafte", "week", "date", "deliver", "delivery", "address", "office",
    "st", "nd", "rd", "th"}
MONTH_WORD = re.compile(r"^(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*$")
# need_spec with a mixed message: these are taken out before the rest is the specification
DATE_PATTERNS = (hinglish.DAY_MONTH, hinglish.MONTH_DAY, hinglish.DAY_OF_MONTH, hinglish.DAY_AFTER_BY,
                 hinglish.WEEKDAY_NEXT, hinglish.WEEKDAY_THIS, *(p for p, _ in hinglish.RELATIVE))
SPEC_SEPARATOR_WORDS = {"aur", "and", "also", "plus", "with", "lo", "h", "hai", "ye", "yeh", "code", "codes"}
NO_SPEC = re.compile(r"^(none|no|nothing|no spec|no specification|nahi|kuch nahi|koi nahi|na)[\s.!]*$",
                     re.IGNORECASE)
NO_DATE_PROMISE = say("p.no_date_promise", lang="en")
SOURCING_STATUSES = {"awaiting_procurement": "procurement is checking whether it can be sourced",
                     "awaiting_requester_confirmation": "waiting for you to confirm the cost"}
# Owner change b (2 Dec): steps of a draft that is not raised yet; one started again elsewhere stops here
DRAFT_STEPS = {"need_details", "choose_item", "confirm_date", "need_codes", "need_confirm", "need_spec",
               "offer_sourcing"}
# Steps where the item is being described: a ticket / hotel / cab / food message here leaves the dialog
ITEM_STEPS = {None, "need_details", "choose_item", "offer_sourcing", "need_spec"}


def inr(value) -> str:
    """'13500.00' -> '₹13,500' (Indian grouping, paise only when not zero), as P2P writes it."""
    amount = Decimal(str(value)).quantize(Decimal("0.01"))
    whole, _, paise = f"{amount:.2f}".partition(".")
    head, tail, groups = whole[:-3], whole[-3:], []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return "₹" + ",".join(groups + [tail]) + ("" if paise == "00" else f".{paise}")


def _word_forms(word: str) -> set[str]:
    """A word and its simple singular ("desks" -> desk), the same rule as P2P's item search."""
    forms = {word}
    if len(word) > 3 and word.endswith("es"):
        forms.add(word[:-2])
    if len(word) > 2 and word.endswith("s"):
        forms.add(word[:-1])
    return forms


def _same_address(a: str | None, b: str | None) -> bool:
    """Same address when only case, spaces or punctuation differ ("Delhi 110062" = "delhi110062")."""
    key = lambda s: re.sub(r"[\W_]+", "", (s or "").casefold())   # noqa: E731
    return bool(a) and bool(b) and key(a) == key(b)


def _today() -> date:
    """Today's date (one place, so tests can fix it)."""
    return date.today()


def _reply(answer: str, step: dict | None, actions: list[dict] | None = None, *, status: str = "ANSWERED",
           reason: str | None = None) -> dict:
    """A graph update with a fixed answer (respond keeps it). step None = the dialog is finished.
    Button labels follow the reply language; the reply text a button sends stays English (code matches it)."""
    actions = [dict(a, label=texts.label(a["label"])) for a in actions or []]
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
        return None, say("p.qty_number")
    if not d.is_finite() or d <= 0:
        return None, say("p.qty_positive")
    if d != d.quantize(Decimal("0.001")):
        return None, say("p.qty_decimals")
    return format(d.normalize(), "f"), None


def _need_by(value: str | None, today: date) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    try:
        d = date.fromisoformat(value)
    except ValueError:
        return None, say("p.need_by_format")
    if d < today:
        return None, say("p.need_by_past")
    return d.isoformat(), None


class RequestAgent:
    def __init__(self, llm: LLMClient, p2p: P2PClient | None) -> None:
        self.llm, self.p2p = llm, p2p

    # ------------------------------------------------------------ new purchase / open step
    async def purchase(self, principal: UserPrincipal, message: str, open_step: dict | None,
                       today: date | None = None, *, history: list[dict] | None = None,
                       summary: str | None = None, drafts=None, language: str | None = None) -> dict:
        """drafts: memory.P2PDrafts (the user's own earlier steps, read on demand); None = no reuse (tests).
        language: from classify (a new request); in an open step the extraction's language wins, and a button reply
        (no model call) keeps the language saved on the step (draft["lang"])."""
        token = texts.use(language or (open_step or {}).get("lang") or "en")
        try:
            result = await self._purchase(principal, message, open_step, today, history=history, summary=summary,
                                          drafts=drafts)
            nxt = result.get("p2p_next")
            if isinstance(nxt, dict):
                nxt.pop(GO_AHEAD, None)     # P2.4 fix B: the go-ahead counts for THIS message only, never later
                nxt["lang"] = texts.current()
            result["language"] = texts.current()
            return result
        finally:
            texts._current.reset(token)

    async def status(self, principal: UserPrincipal, question: str, in_dialog: bool = False,
                     language: str | None = None) -> dict:
        if language is None:
            return await self._status(principal, question, in_dialog)
        with texts.using(language):
            return await self._status(principal, question, in_dialog)

    async def projects(self, principal: UserPrincipal, language: str | None = None) -> dict:
        with texts.using(language or "en"):
            return await self._projects(principal)

    async def _purchase(self, principal: UserPrincipal, message: str, open_step: dict | None,
                        today: date | None = None, *, history: list[dict] | None = None,
                        summary: str | None = None, drafts=None) -> dict:
        today = today or _today()
        if self.p2p is None:
            return _reply(say("p.unavailable"), None, status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")
        draft = dict(open_step or {})
        draft.pop(GO_AHEAD, None)
        draft.setdefault("request_id", f"chat-{uuid.uuid4()}")
        step = draft.get("step")
        text = " ".join(message.split())
        # Owner change b (2 Dec): a draft that was started again in a newer chat is never continued here
        if (drafts is not None and open_step and step in DRAFT_STEPS
                and await drafts.reused_elsewhere(draft["request_id"])):
            log.info("p2p_draft_started_elsewhere", extra={"step": step})
            return _reply(say("p.started_elsewhere"), {"step": "started_elsewhere"}, [T.START_NEW])
        if step == "started_elsewhere":
            return self._start_new() if text == T.START_NEW["reply"] else {"p2p_left": True, "p2p_step": None}
        if step == "offer_earlier" and text == T.START_NEW["reply"]:
            return self._start_new()
        # P2.4 fix B: "...then send for approval" / "bhej do" in the same message as valid codes raises the
        # ticket at once (catalogue requests only: a typo must never start procurement).
        if (step in (None, "need_details", "need_codes", "need_confirm") and draft.get("source") != "non_catalogue"
                and hinglish.go_ahead(message)):
            draft[GO_AHEAD] = True
        if step == "confirm_cost":                          # P1.7: buttons under a status answer
            return await self._confirm_cost_reply(principal, draft, message)
        if step == "offer_sourcing":                        # P1.7: ask procurement / describe again
            offered = self._offer_reply(draft, message, today)
            if offered is not None:                         # a button or a clear yes: no model call
                return offered                              # anything else is read below, then _at_offer
        if step == "offer_earlier" and (text == T.USE_EARLIER["reply"] or self._yes_to_earlier(text)):
            facts = p2p_extract.PurchaseFacts(intent="reuse")    # a button, a clear yes or "vahi": no model call
        else:
            facts = self._button(draft, message)            # a button reply needs no model call (fix D5)
        # owner decision 2 Dec: the earlier draft is read only while this request has no item yet
        earlier = None
        if drafts is not None and facts is None and step in (None, "need_details") and not self._has_item(draft):
            earlier = await drafts.earlier()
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
                                                  today=today, draft=open_step, history=history, summary=summary,
                                                  earlier=earlier)
            except AllModelsFailed:
                return {"status": "SERVICE_ERROR", "reason": "LLM_UNAVAILABLE", "p2p_next": open_step}
            if facts is None:                               # did not parse twice: ask the same question again
                return self._ask_again(draft)
            facts = self._fill_gaps(facts, message, today, step)
        if facts.language:                                  # the same extraction call read the language
            # owner decision 2 Dec: "en" with 2+ clear Hinglish words is Hinglish (never the other way)
            texts.use("hinglish" if facts.language == "en" and hinglish.looks_hinglish(message) else facts.language)
        if self._not_a_purchase(step, facts, message):    # tickets, hotel, cab, food, personal: not P2P
            log.info("p2p_not_a_purchase", extra={"step": step})
            return {"p2p_left": True, "p2p_step": None}
        if in_dialog and facts.intent == "status":
            return await self._status_in_dialog(principal, draft, message)
        if (drafts is not None and step in (None, "need_details") and not self._has_item(draft) and not facts.item
                and facts.intent not in ("cancel", "status")
                and (facts.intent == "reuse" or hinglish.refers_back(message))):
            return self._offer_earlier(draft, earlier, facts, today, drafts.days)   # "same order again"
        result = await self._decide(principal, draft, open_step, facts, message, today)
        return self._with_delivery_time(result, draft, facts, today)

    async def _decide(self, principal: UserPrincipal, draft: dict, open_step: dict | None, facts, message: str,
                      today: date) -> dict:
        step = draft.get("step")
        if step == RAISED:                                  # the ticket exists: only an address change is answered
            if facts.intent == "change_address" or facts.delivery_location:
                return _reply(say("p.raised_address", ticket=draft.get("ticket_number") or "request"), None)
            return {"p2p_left": True, "p2p_step": None}
        if open_step and facts.intent == "cancel":
            log.info("p2p_request_stopped", extra={"step": step})
            return _reply(say("p.stopped"), None)
        if step in ("need_codes", "need_confirm") and not facts.has_facts() and (
                facts.intent == "wait" or (facts.intent in ("continue", "other") and hinglish.waits_for_someone(message))):
            return self._kept(draft)                        # "let me check with partner": nothing asked again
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
            if step == "offer_earlier":
                return await self._at_offer_earlier(principal, draft, facts, message, today)
            if step == "offer_sourcing":
                return await self._at_offer(principal, draft, facts, message, today)
            if step == "need_confirm":
                return await self._at_confirm(principal, draft, facts)
            if step == "need_codes":
                return await self._at_codes(principal, draft, facts)
            return await self._at_details(principal, draft, facts, message, today)
        except P2PUnavailable as error:
            log.warning("p2p_unavailable", extra={"error": str(error)})
            return _reply(say("p.unavailable"), open_step, (open_step or {}).get("actions"),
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
        if text in (CONFIRM_REPLY, SOURCING_CONFIRM_REPLY) and draft.get("step") == "need_confirm":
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
        days = f"{lead['min']}" if lead["min"] == lead["max"] else say("p.range", low=lead["min"], high=lead["max"])
        return say("p.days", days=days)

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
            return say("p.item_unclear_time")
        lead = step.get("lead_time_days")
        when = hinglish.readable_date(asked, today)
        level = self._lead_level(asked, lead, today)
        if level is None:
            return say("p.no_lead", when=when)
        days = self._lead_text(lead)
        return say({"too_soon": "p.too_soon", "tight": "p.tight", "ok": "p.ok"}[level], when=when, days=days)

    def _with_delivery_time(self, result: dict, draft: dict, facts, today: date) -> dict:
        """A side question about the delivery time is answered from P2P's lead time, in front of the reply.
        P1.6: a question with a date ("30 tk mil jyga?") gets a verdict first; at the lead-time warning the
        warning's first sentence would only repeat it, so only its question and buttons follow."""
        if not (facts.asks_delivery_time and result.get("fixed_answer") and result.get("answer")):
            return result
        step = {**draft, **(result.get("p2p_next") or {})}
        if step.get("source") == "non_catalogue" or step.get("step") == "offer_sourcing":   # P1.7: no verdict
            return {**result, "answer": f"{say("p.no_date_promise")} {result['answer']}"}
        asked = self._asked_date(facts, today)
        if asked:
            answer = result["answer"]
            if step.get("step") == "confirm_date" and step.get("need_by"):
                warning, _ = self._date_warning(step)
                answer = answer.replace(warning, say("p.keep_or_later"))
            return {**result, "answer": f"{self._verdict(asked, step, today)} {answer}"}
        if step.get("step") == "confirm_date":          # the warning already says how long delivery takes
            return result
        lead = self._lead_text(step.get("lead_time_days") or draft.get("lead_time_days"))
        note = say("p.usual_delivery", lead=lead) if lead else say("p.delivery_unknown")
        return {**result, "answer": f"{note} {result['answer']}"}

    # ------------------------------------------------------------ bugs F and G
    async def _status_in_dialog(self, principal: UserPrincipal, draft: dict, message: str) -> dict:
        """Bug G: the normal status answer, then one short line with the open question. Step, slots and buttons
        stay as they are."""
        status = await self.status(principal, message, in_dialog=True)
        question, actions = self._question(draft, short=True)
        return _reply(say("p.back_to_request", status=status["answer"], question=question), draft, actions,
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
            return _reply(say("p.new_need_by"), draft, [CANCEL])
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
        text = say("p.date_warning", lead=self._lead_text(draft.get("lead_time_days")), date=draft["need_by"],
                   keep_or_later=say("p.keep_or_later"))
        return text, self._date_actions(draft)

    def _date_reask(self, draft: dict) -> tuple[str, list[dict]]:
        """The date question asked again, in other words than the warning (never the same text twice)."""
        text = say("p.date_reask", date=draft["need_by"], lead=self._lead_text(draft.get("lead_time_days")))
        return text, self._date_actions(draft)

    def _date_unclear(self, draft: dict) -> dict:
        """Replies that say nothing usable: the short re-ask, then the plain question, taking turns."""
        count = int(draft.get("date_unclear") or 0)
        draft["date_unclear"] = count + 1
        if count % 2 == 0:
            text, actions = self._date_reask(draft)
            return _reply(say("p.not_caught") + text, draft, actions)
        return _reply(say("p.date_plain"), draft, self._date_actions(draft))

    async def _at_confirm_date(self, principal: UserPrincipal, draft: dict, facts, message: str) -> dict | None:
        """Bug E2. A reply to the lead-time warning. Returns a reply, or None when the normal flow goes on with a
        new date (facts.need_by) or the kept date (date_ok)."""
        new_date = facts.need_by if facts.need_by and facts.need_by != draft.get("need_by") else None
        text = " ".join(message.split())
        if not new_date and (text == LATER_REPLY or hinglish.date_choice(message) == "later"):
            draft.update(step="need_details", need_by=None, date_ok=None, date_unclear=0)
            return _reply(say("p.new_need_by"), draft, [CANCEL])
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
            notes.append(say("p.noted_codes_date", codes=codes))
        quantity, _ = _quantity(facts.quantity)
        if quantity and quantity != draft.get("quantity"):
            draft["quantity"] = quantity
            notes.append(say("p.qty_updated", quantity=quantity))
        if facts.asks_delivery_time:
            notes.append(say("p.usual_delivery", lead=self._lead_text(draft.get("lead_time_days"))))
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
            return say("p.share_address"), [CANCEL]
        if step == "confirm_date":
            return self._date_reask(draft)                # after an address change etc.: not the full warning
        if step == "offer_earlier":
            merged = {**(draft.get("earlier") or {}), **{k: draft[k] for k in ("quantity", "need_by",
                                                                                "delivery_location") if draft.get(k)}}
            return say("p.earlier_short", draft=T.draft_line(merged)), self._earlier_actions()
        if step == "offer_sourcing":
            return self._offer_short(draft), self._offer_actions()
        if step == "need_spec":
            return self._spec_question(draft), [CANCEL]
        if step == "need_confirm":
            if draft.get("source") == "non_catalogue":
                return say("p.send_to_procurement"), self._confirm_actions(draft)
            return say("p.send_for_approval"), self._confirm_actions(draft)
        if step == "need_codes":
            return say("p.give_codes"), [CANCEL]
        if step == "choose_item":
            return say("p.pick_item"), self._item_actions(draft)
        return self._details_question(draft), [CANCEL] if step else []

    def _ask_again(self, draft: dict) -> dict:
        question, actions = self._question(draft)
        if not draft.get("step"):
            draft = {**draft, "step": "need_details"}
        return _reply(say("p.not_understood") + question, draft, actions)

    # ------------------------------------------------------------ waiting for the partner, the same order again
    # Owner decisions 2 Dec. Texts in app/pipeline/p2p_texts.py.
    @staticmethod
    def _not_a_purchase(step: str | None, facts, message: str) -> bool:
        """Owner decisions 2 Dec: a ticket (travel), hotel, cab, car hire, food or anything personal is never a P2P
        item: the dialog ends and the message is answered the normal way (never the procurement offer). The model
        says change_topic; plain code checks the item, and the whole message while an item is being described."""
        if facts.intent in ("cancel", "status"):
            return False
        if facts.intent == "change_topic" or hinglish.not_a_purchase(facts.item):
            return True
        return step in ITEM_STEPS and hinglish.not_a_purchase(message)

    @staticmethod
    def _has_item(draft: dict) -> bool:
        return bool(draft.get("item_code") or draft.get("item_name") or draft.get("sourcing_item"))

    def _kept(self, draft: dict) -> dict:
        """The requester will come back with the codes (or the yes): nothing is changed or asked again."""
        log.info("p2p_draft_kept", extra={"step": draft.get("step")})
        if draft.get("step") == "need_confirm":
            return _reply(say("p.kept_confirm", draft=T.draft_line(draft)), draft, self._confirm_actions(draft))
        return _reply(say("p.kept_codes", draft=T.draft_line(draft)), draft, [CANCEL])

    def _start_new(self) -> dict:
        draft = {"request_id": f"chat-{uuid.uuid4()}", "step": "need_details"}
        return _reply(self._details_question(draft), draft, [CANCEL])

    @staticmethod
    def _earlier_actions() -> list[dict]:
        return [T.USE_EARLIER, T.START_NEW, CANCEL]

    @staticmethod
    def _yes_to_earlier(text: str) -> bool:
        """At the offer: a clear yes, or a pointer back ("jo upr address aur quantity btayi thi vhi h")."""
        if hinglish.GO_NEGATION.search(text):
            return False
        return bool(CLEAR_YES.match(text)) or hinglish.refers_back(text, strict=False)

    def _offer_earlier(self, draft: dict, earlier: dict | None, facts, today: date, days: int) -> dict:
        """Offer the requester's own newest earlier draft (never another user's: memory.P2PDrafts). What this
        message itself says (quantity, date, address, codes) is kept and wins over the earlier values."""
        problems = self._keep_slots(draft, facts, today)
        if not earlier:
            draft["step"] = "need_details"
            return _reply(" ".join(problems + [say("p.no_earlier", days=days), self._details_question(draft)]),
                          draft, [CANCEL])
        draft.update(step="offer_earlier", earlier=earlier)
        log.info("p2p_earlier_offered")
        shown = {**earlier, **{k: draft[k] for k in ("quantity", "need_by", "delivery_location") if draft.get(k)}}
        text = say("p.earlier_offer", day=T.day_text(earlier.get("at"), year=False), draft=T.draft_line(shown))
        return _reply(" ".join(problems + [text]), draft, self._earlier_actions())

    async def _at_offer_earlier(self, principal: UserPrincipal, draft: dict, facts, message: str,
                                today: date) -> dict:
        if facts.item:                                       # a different item: a new request after all
            fresh = {"request_id": f"chat-{uuid.uuid4()}", "step": "need_details"}
            return await self._at_details(principal, fresh, facts, message, today)
        if facts.intent in ("reuse", "confirm"):
            return await self._use_earlier(principal, draft, facts, today)
        problems = self._keep_slots(draft, facts, today)     # e.g. only a quantity: kept, the offer comes again
        question, actions = self._question(draft)
        return _reply(" ".join(problems + [question]), draft, actions)

    async def _use_earlier(self, principal: UserPrincipal, draft: dict, facts, today: date) -> dict:
        """Continue from the earlier draft under a NEW request id (so P2P estimates with today's prices).
        reused_from marks the old draft as done; the date goes through the normal rules again; codes are
        never copied (the code question comes next)."""
        earlier = draft.get("earlier") or {}
        fresh = {"request_id": f"chat-{uuid.uuid4()}", "reused_from": earlier.get("request_id")}
        for key in ("item_code", "item_name", "source", "specification", "spec_given", "lead_time_days"):
            if earlier.get(key) is not None:
                fresh[key] = earlier[key]
        for key in ("quantity", "delivery_location", "need_by", "pending_codes"):
            value = draft.get(key) or (earlier.get(key) if key != "pending_codes" else None)
            if value:
                fresh[key] = value
        problems = self._keep_slots(fresh, facts, today)     # this message wins ("same, but 3")
        notes = []
        if fresh.get("need_by") and fresh["need_by"] < today.isoformat():
            notes.append(say("p.date_passed", date=T.day_text(fresh["need_by"])))
            fresh["need_by"] = None
        log.info("p2p_draft_reused", extra={"source": fresh.get("source") or "catalogue"})
        empty = p2p_extract.PurchaseFacts()
        if fresh.get("source") == "non_catalogue":
            fresh.update(step="need_spec", spec_asked=True)
            result = await self._at_spec(principal, fresh, empty, "", today)
        else:
            fresh["step"] = "need_details"
            result = await self._at_details(principal, fresh, empty, "", today)
        lead = " ".join(problems + notes)
        return {**result, "answer": f"{lead} {result['answer']}"} if lead else result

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
            return _reply(say("p.share_address"), draft, [CANCEL])
        if len(address) > MAX_ADDRESS:
            draft["awaiting_address"] = True
            return _reply(say("p.address_too_long", max=MAX_ADDRESS),
                          draft, [CANCEL])
        draft.pop("awaiting_address", None)
        if draft.get("requisition_id"):            # after the estimate the request exists in P2P: change it there
            try:
                answer = await self.p2p.change_delivery(principal.token, draft["requisition_id"], address)
            except P2PRefused as error:
                if error.code == "already_submitted":
                    return _reply(say("p.raised_address", ticket=draft.get("ticket_number") or "request"), None)
                if error.code == "invalid_fields":
                    draft["awaiting_address"] = True
                    return _reply(say("p.address_invalid"), draft, [CANCEL])
                return self._refused(error)
            address = answer.get("delivery_location") or address
        draft["delivery_location"] = address       # before the estimate it is only a slot
        log.info("p2p_address_changed", extra={"step": draft.get("step")})   # never the address itself
        question, actions = self._question(draft)
        return _reply(say("p.address_updated", address=address, question=question), draft, actions)

    # ------------------------------------------------------------ stage 1: item, quantity, date
    @staticmethod
    def _item_actions(draft: dict) -> list[dict]:
        return [{"label": f"{o['name']} ({o['item_code']})", "reply": f"{o['name']} ({o['item_code']})"}
                for o in draft.get("options") or []] + [CANCEL]

    @staticmethod
    def _details_question(draft: dict, short: bool = False) -> str:
        missing = [say(name) for key, name in (("item_code", "p.the_item"), ("quantity", "p.the_quantity"),
                                               ("need_by", "p.the_need_by")) if not draft.get(key)]
        if not missing:                               # e.g. the date was reopened and is filled again
            return say("p.need_by_only")
        text = say("p.tell_me", missing=texts.join(missing))
        if not draft.get("delivery_location") and not short:
            text += say("p.location_hint")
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
        if draft.get("source") == "non_catalogue":       # P1.7: the item is not in the catalogue
            return await self._at_spec(principal, draft, facts, message, today)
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
        if facts.project_code or facts.task_code:        # P2.4 fix A: codes in the item message are not asked again;
            pending = draft.get("pending_codes") or {}   # _estimate checks them right after the estimate
            draft["pending_codes"] = {"project_code": facts.project_code or pending.get("project_code"),
                                      "task_code": facts.task_code or pending.get("task_code")}

        if facts.item and not draft.get("item_code"):    # catalogue match: the item must exist (section 9)
            items = await self.p2p.search_items(token, facts.item[:100]) if len(facts.item) >= 2 else []
            if not items:
                # P1.7: ask once; only "Ask procurement" or a clear yes starts sourcing (a typo never raises a ticket)
                draft.update(step="offer_sourcing", sourcing_item=" ".join(facts.item.split())[:200], options=None)
                if facts.project_code or facts.task_code:   # fix 5: codes given with the item are kept
                    self._keep_slots(draft, p2p_extract.PurchaseFacts(project_code=facts.project_code,
                                                                     task_code=facts.task_code), today)
                return _reply(" ".join(problems + [self._offer_text(draft)]), draft, self._offer_actions())
            elif len(items) == 1:
                draft.update(item_code=items[0]["item_code"], item_name=items[0]["name"], options=None,
                             lead_time_days=items[0].get("lead_time_days"))
            else:
                draft.update(step="choose_item", options=[{"item_code": i["item_code"], "name": i["name"],
                                                           "unit": i.get("unit"),
                                                           "lead_time_days": i.get("lead_time_days")}
                                                          for i in items])
                text = " ".join(problems + [say("p.found_items", n=len(items), item=facts.item)])
                return _reply(text, draft, self._item_actions(draft))
        if draft.get("step") == "choose_item" and not draft.get("item_code"):
            return _reply(" ".join(problems + [say("p.pick_item")]), draft, self._item_actions(draft))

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
                return _reply(say("p.please_check", problems=text, question=self._details_question(draft)), draft, [CANCEL])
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
            # codes given earlier (with the item, P2.4 fix A, or while the date was open, bug E2): checked now,
            # right after the estimate (stage order kept); P2P's "Please give the project code..." is not repeated
            answer_text = answer["text"].split(" Please give the project code")[0]
            text = answer_text + f"\n\nDelivery to: {answer.get('delivery_location')}. Need by: {answer['need_by']}."
            codes = await self._at_codes(principal, draft, p2p_extract.PurchaseFacts(**pending))
            return {**codes, "answer": f"{text}\n\n{codes['answer']}"}
        return _reply(text, draft, [CANCEL])

    # ------------------------------------------------------------ P1.7: an item that is not in the catalogue
    @staticmethod
    def _offer_text(draft: dict) -> str:
        return say("p.not_in_catalogue", item=draft.get("sourcing_item"))

    @staticmethod
    def _offer_actions() -> list[dict]:
        return [ASK_PROCUREMENT, DESCRIBE_AGAIN, CANCEL]

    @staticmethod
    def _offer_short(draft: dict) -> str:
        """The offer asked again in short (P1.7 manual test fix 4)."""
        return say("p.offer_short", item=draft.get("sourcing_item"))

    def _clear_yes(self, text: str, draft: dict) -> bool:
        """A clear yes to the offer, read by code (no model call). A negation (no, nahi, mat, not ...) never
        counts. Yes is:
          - a yes on its own ("yes", "haan", "ok");
          - a yes word together with procurement / source ("haan procurement se mangwa do", "yes source it");
          - a reply that STARTS with a yes word and has no new item words ("yes,usne puch lo", "haan unse pooch
            lo", "ok kar do"; second manual-test round)."""
        if hinglish.NEGATION.search(text):
            return False
        if CLEAR_YES.match(text) or (YES_WORD.search(text) and SOURCING_WORD.search(text)):
            return True
        if not STARTS_WITH_YES.match(text):
            return False
        known = set()
        for w in self._item_words(draft.get("sourcing_item")):
            known |= _word_forms(w)
        return all(w in YES_FILLER or _word_forms(w) & known for w in self._item_words(text))

    def _offer_reply(self, draft: dict, message: str, today: date) -> dict | None:
        """The answer to the offer, read by code (no model call). None = read it with the model (_at_offer)."""
        text = " ".join(message.split())
        if text == ASK_PROCUREMENT["reply"] or self._clear_yes(text, draft):
            found = hinglish.need_by_date(text, today)      # "haan, 20 dec tk, procurement se mangwa do"
            if found and not draft.get("need_by"):
                draft["need_by"] = found.isoformat()
            draft.update(step="need_spec", source="non_catalogue", item_name=draft.pop("sourcing_item", None),
                         item_code=None, lead_time_days=None, spec_asked=True)
            log.info("p2p_sourcing_started")
            return _reply(say("p.sourcing_started", item=draft["item_name"])
                          + self._spec_question(draft), draft, [CANCEL])
        if text == DESCRIBE_AGAIN["reply"]:
            draft.update(step="need_details", sourcing_item=None, item_code=None)
            return _reply(say("p.describe_again"), draft, [CANCEL])
        return None

    @staticmethod
    def _item_words(text: str | None) -> set[str]:
        """The words that name a thing: no numbers, dates, codes or filler words ("20 dec tk" -> nothing)."""
        words = re.findall(r"[a-z][a-z\-]*", (text or "").casefold())
        return {w for w in words if w not in ITEM_FILLER and not MONTH_WORD.match(w)}

    def _new_item(self, facts, draft: dict) -> bool:
        """Fix 4: only different item words are a new description. The same item again, or a reply that only
        adds date, quantity, codes or address, is not."""
        if facts.project_code and facts.item and facts.item.upper() in (facts.project_code, facts.task_code):
            return False
        words = self._item_words(facts.item)
        if not words:
            return False
        known = set()
        for w in self._item_words(draft.get("sourcing_item")):
            known |= _word_forms(w)
        return not all(_word_forms(w) & known for w in words)

    async def _at_offer(self, principal: UserPrincipal, draft: dict, facts, message: str, today: date) -> dict:
        """A reply to the offer that is not a button or a clear yes (fix 4). A new item -> a new search.
        Otherwise the date, quantity, codes and address are kept for later and the short question comes again."""
        if self._new_item(facts, draft):
            draft.update(step="need_details", sourcing_item=None, options=None)
            return await self._at_details(principal, draft, facts, message, today)
        problems = self._keep_slots(draft, facts, today)
        return _reply(" ".join(problems + [self._offer_short(draft)]), draft, self._offer_actions())

    @staticmethod
    def _leftover_spec(text: str, facts) -> str:
        """Second manual-test round: "laser, colour -> 20 dec tk chahiye aur ye h code - PRJ-101 T01" -> "laser,
        colour". Take out the codes, the address, the date phrases and the quantity, then filler words and
        separators ("->", ",", "aur"); what is left is the specification ("" when nothing is left)."""
        left = text
        for value in (facts.project_code, facts.task_code, facts.delivery_location):
            if value:
                left = re.sub(re.escape(value), " ", left, flags=re.IGNORECASE)
        for pattern in DATE_PATTERNS:
            left = pattern.sub(" ", left)
        if facts.quantity:
            left = re.sub(rf"(?<![\w.]){re.escape(facts.quantity)}(?![\w.])", " ", left, count=1)
        kept = []
        for token in left.split():
            word = re.sub(r"[^\w]", "", token).casefold()
            if word and word not in ITEM_FILLER and word not in SPEC_SEPARATOR_WORDS:
                kept.append(token)
        return re.sub(r"^[\W_]+|[\W_]+$", "", " ".join(kept))

    @staticmethod
    def _keep_slots(draft: dict, facts, today: date) -> list[str]:
        """Date, quantity, address and codes from this message, saved for the next steps (fixes 4 and 5).
        Codes wait in pending_codes and are checked with P2P right after the draft request exists."""
        problems = []
        quantity, problem = _quantity(facts.quantity)
        problems += [problem] if problem else []
        need_by, problem = _need_by(facts.need_by, today)
        problems += [problem] if problem else []
        draft.update({k: v for k, v in (("quantity", quantity), ("need_by", need_by),
                                        ("delivery_location", facts.delivery_location)) if v})
        if facts.project_code or facts.task_code:
            pending = draft.get("pending_codes") or {}
            draft["pending_codes"] = {"project_code": facts.project_code or pending.get("project_code"),
                                      "task_code": facts.task_code or pending.get("task_code")}
        return problems

    @staticmethod
    def _spec_question(draft: dict) -> str:
        missing = []
        if not draft.get("spec_given"):
            missing.append(say("p.the_spec"))
        if not draft.get("quantity"):
            missing.append(say("p.the_quantity"))
        if not draft.get("need_by"):
            missing.append(say("p.the_wanted_date"))
        if not missing:
            return say("p.spec_date_only")
        return say("p.tell_me", missing=texts.join(missing)) + say("p.spec_note")

    async def _at_spec(self, principal: UserPrincipal, draft: dict, facts, message: str, today: date) -> dict:
        """Item name, specification, quantity, wanted date and address. No estimate, no lead-time verdict, no
        promised date (owner decision, 25 Nov)."""
        codes_before = draft.get("pending_codes")
        problems = self._keep_slots(draft, facts, today)    # fix 5: codes and address are kept too
        spec = facts.specification
        text = " ".join(message.split())
        if spec is None and not draft.get("spec_given") and draft.get("spec_asked"):
            other = (facts.quantity or facts.need_by or facts.delivery_location or facts.project_code
                     or facts.task_code)
            if NO_SPEC.match(text):
                spec = "none"
            elif not other and text:                      # the bot asked for it: the whole message is the spec
                spec = text
            elif other:                                   # a mixed message: what is left is the spec
                spec = self._leftover_spec(text, facts) or None
        if spec is not None:
            draft.update(specification=None if NO_SPEC.match(spec) else spec[:2000], spec_given=True)
        draft["spec_asked"] = True
        if not (draft.get("spec_given") and draft.get("quantity") and draft.get("need_by")):
            draft["step"] = "need_spec"
            pending = draft.get("pending_codes")
            if pending and pending != codes_before:          # never asked again later
                codes = " / ".join(c for c in pending.values() if c)
                problems.append(say("p.noted_codes_details", codes=codes))
            return _reply(" ".join(problems + [self._spec_question(draft)]), draft, [CANCEL])
        try:
            answer = await self.p2p.start_sourcing(
                principal.token, request_id=draft["request_id"], item_name=draft["item_name"],
                specification=draft.get("specification"), quantity=draft["quantity"], need_by=draft["need_by"],
                delivery_location=draft.get("delivery_location"))
        except P2PRefused as error:
            if error.code in ("no_reporting_partner", "requester_not_active"):
                return _reply(error.message, None)
            if error.code == "invalid_fields":
                for field in [e.get("field") for e in error.details.get("errors", [])]:
                    draft.pop(field, None)
                draft["step"] = "need_spec"
                return _reply(f"{error.message} {self._spec_question(draft)}", draft, [CANCEL])
            return self._refused(error)
        draft.update(step="need_codes", requisition_id=answer["requisition_id"],
                     delivery_location=answer.get("delivery_location"))
        pending = draft.pop("pending_codes", None)
        if pending and (pending.get("project_code") or pending.get("task_code")):
            # fix 5: the codes were given already, so P2P's "Please give the project code..." is not repeated
            noted = answer["text"].split(" Please give the project code")[0]
            reply = noted + f"\n\nDelivery to: {answer.get('delivery_location')}."
            codes = await self._at_codes(principal, draft, p2p_extract.PurchaseFacts(**pending))
            return {**codes, "answer": f"{reply}\n\n{codes['answer']}"}
        reply = answer["text"] + f"\n\nDelivery to: {answer.get('delivery_location')}."
        return _reply(reply, draft, [CANCEL])

    @staticmethod
    def _cost_actions(number: str) -> list[dict]:
        return [{"label": "Send for approval", "reply": f"Send {number} for approval"},
                {"label": "Cancel request", "reply": f"Cancel {number}"}]

    async def _confirm_cost_reply(self, principal: UserPrincipal, draft: dict, message: str) -> dict:
        """The buttons under a status answer for a ticket whose cost waits for the requester (no model call).
        Any other message goes the normal way."""
        number, text = draft.get("ticket_number"), " ".join(message.split())
        actions = self._cost_actions(number) if number else []
        if not actions or text not in (actions[0]["reply"], actions[1]["reply"]):
            return {"p2p_left": True, "p2p_step": None}
        try:
            if text == actions[0]["reply"]:
                answer = await self.p2p.confirm_cost(principal.token, number)
            else:
                answer = await self.p2p.cancel_ticket(principal.token, number)
        except P2PUnavailable:
            return _reply(say("p.unavailable"), draft, actions, status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")
        except P2PRefused as error:
            return self._refused(error)
        log.info("p2p_cost_answered", extra={"action": answer.get("action")})
        return _reply(answer.get("text") or f"{number}: {texts.status_word(answer.get('status') or '')}.", None)

    # ------------------------------------------------------------ stages 2 and 3: codes, approver, budget
    @staticmethod
    def _confirm_actions(draft: dict | None = None) -> list[dict]:
        if (draft or {}).get("source") == "non_catalogue":
            return [{"label": "Yes, send to procurement", "reply": SOURCING_CONFIRM_REPLY}, CANCEL]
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
            missing = texts.join([say(n) for v, n in ((project, "p.project_code"), (task, "p.task_code")) if not v])
            return _reply(say("p.give_missing", missing=missing), draft, [CANCEL])
        go = bool(draft.pop(GO_AHEAD, None))            # P2.4 fix B: the same message said "send for approval"
        not_sent = f" {say('p.nothing_sent')}" if go else ""
        try:
            answer = await self.p2p.codes(principal.token, draft["requisition_id"], project, task)
        except P2PRefused as error:
            if error.code == "wrong_code":           # P2P says exactly which code is wrong (stage 2)
                which = error.details.get("which")
                draft.update(wrong_code=which or True, **{f"{which}_code": None} if which in ("project", "task")
                             else {})
                # P2.5 fix 6d: P2P's message already says what to do ("Please check the task code."); one ask only
                return _reply(error.message + not_sent + say("p.wrong_code_suffix"), draft, [CANCEL])
            return self._refused(error)
        draft["wrong_code"] = None
        if answer.get("status") == "on_hold_budget":  # stage 3: no figures for the requester; codes again later
            return _reply(answer["text"] + not_sent + say("p.budget_hold_suffix"),
                          draft, [CANCEL])
        draft["step"] = "need_confirm"
        if go and draft.get("source") != "non_catalogue":
            # the codes are valid and the requester already said yes: raise the ticket now and say what was done
            log.info("p2p_go_ahead_in_message")
            raised = await self._at_confirm(principal, draft, p2p_extract.PurchaseFacts(intent="confirm"))
            valid = answer["text"].replace(" Shall I send the approval request?", "")
            if (raised.get("p2p_next") or {}).get("step") == RAISED:
                return {**raised, "answer": say("p.sent_as_asked", valid=valid, raised=raised["answer"])}
            return {**raised, "answer": f"{valid}\n\n{raised['answer']} {say('p.nothing_sent')}"}   # e.g. budget short
        return _reply(answer["text"], draft, self._confirm_actions(draft))

    # ------------------------------------------------------------ stage 4: raise the RT ticket
    async def _at_confirm(self, principal: UserPrincipal, draft: dict, facts) -> dict:
        if facts.project_code or facts.task_code:    # changed codes: check again first
            draft.update(step="need_codes", project_code=None, task_code=None)
            return await self._at_codes(principal, draft, facts)
        if facts.intent != "confirm":
            question, actions = self._question(draft)
            return _reply(say("p.reply_yes_or_cancel", question=question), draft, actions)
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
        if draft.get("reused_from"):                 # the earlier draft it came from is done too (never offered)
            raised["reused_from"] = draft["reused_from"]
        return _reply(answer["text"] + say("p.follow_raised"), raised)

    @staticmethod
    def _refused(error: P2PRefused) -> dict:
        """Any other refusal (request not found, already submitted...): P2P's message, the dialog ends."""
        log.info("p2p_refused", extra={"code": error.code})
        return _reply(error.message, None)

    # ------------------------------------------------------------ "what is the status of my request?"
    async def _status(self, principal: UserPrincipal, question: str, in_dialog: bool = False) -> dict:
        if self.p2p is None:
            return _reply(say("p.unavailable"), None, status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")
        try:
            tickets = await self.p2p.my_tickets(principal.token)
        except (P2PUnavailable, P2PRefused):
            return _reply(say("p.unavailable"), None, status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")
        asked = {m.upper() for m in RT_NUMBER.findall(question)}
        if asked:
            found = [t for t in tickets if t["ticket_number"] in asked]
            if not found:
                return _reply(say("p.rt_not_found", numbers=", ".join(sorted(asked))), None)
            tickets = found
        if not tickets:
            if in_dialog:
                return _reply(say("p.none_raised_dialog"), None)
            return _reply(say("p.none_yet"), None)
        lines, waiting = [], None
        for t in tickets[:LATEST_TICKETS]:
            line = (f"{t['ticket_number']}: {t['quantity']} {t.get('unit') or ''} {t['item_name']}".replace("  ", " ")
                    + f", {texts.status_word(t['status'])}.")
            sourcing = t.get("sourcing") or {}
            if t["status"] == "awaiting_requester_confirmation" and sourcing.get("total"):
                line += say("p.cost_line", cost=inr(sourcing["total"]), days=sourcing.get("lead_time_days"))
                waiting = waiting or t["ticket_number"]          # buttons for the newest one only
            notes = t.get("customer_notes") or []
            if notes:   # P1.7: for a sourcing request this is procurement's latest update
                line += say("p.latest_update", body=notes[-1]["body"])
            lines.append("- " + line)
        more = say("p.more_requests", n=len(tickets)) if len(tickets) > LATEST_TICKETS else ""
        answer = say("p.your_requests") + "\n".join(lines) + more
        if waiting and not in_dialog:
            actions = self._cost_actions(waiting)
            return _reply(answer, {"step": "confirm_cost", "ticket_number": waiting}, actions)
        return _reply(answer, None)

    # ------------------------------------------------------------ "which projects are running under me?"
    async def _projects(self, principal: UserPrincipal) -> dict:
        if not principal.has_any_role("partner"):
            return _reply(say("p.partners_only"), None)
        if self.p2p is None:
            return _reply(say("p.unavailable"), None, status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")
        try:
            projects = await self.p2p.my_projects(principal.token)
        except (P2PUnavailable, P2PRefused):
            return _reply(say("p.unavailable"), None, status="SERVICE_ERROR", reason="P2P_UNAVAILABLE")
        if not projects:
            return _reply(say("p.no_projects"), None)
        lines = []
        for p in projects:
            tasks = ", ".join(f"{t['task_code']}{'' if t['status'] == 'active' else say('p.closed_task')}"
                              for t in p.get("tasks") or []) or say("p.no_tasks")
            lines.append(f"- {p['project_code']} {p['name']} ({p['status']}). Tasks: {tasks}")
        return _reply(say("p.you_own", n=len(projects), s="s" if len(projects) != 1 else "") + "\n".join(lines),
                      None)

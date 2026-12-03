"""Every fixed reply the Chat service writes itself, in English and Hinglish (owner decisions 2 Dec).

- "en" texts are exactly the texts used before; "hinglish" is Hindi in Roman script (never Devanagari).
- Both languages of a key use the same {placeholders} (tests/test_language.py checks it).
- Amounts and counts are always digits; dates and codes are filled in by code.
- Texts that come from the P2P service itself (estimate, approver, ticket raised, P2P refusals) stay English in this
  batch (open item for a later P2P batch). Documents stay English.

say(key, **values) uses the language of the message being answered (use() / using()), or lang= when given.
"""
from contextlib import contextmanager
from contextvars import ContextVar

LANGUAGES = ("en", "hinglish")
_current: ContextVar[str] = ContextVar("reply_language", default="en")


def norm(value) -> str:
    """'hinglish', 'hi', 'hindi' -> 'hinglish'; anything else -> 'en'."""
    return "hinglish" if str(value or "").strip().lower() in ("hinglish", "hi", "hindi") else "en"


def current() -> str:
    return _current.get()


def use(lang) -> object:
    return _current.set(norm(lang))


@contextmanager
def using(lang):
    token = _current.set(norm(lang))
    try:
        yield
    finally:
        _current.reset(token)


def say(key: str, lang: str | None = None, **values) -> str:
    text = TEXTS[key][norm(lang) if lang else current()]
    return text.format(**values) if values else text


def join(parts: list[str], lang: str | None = None) -> str:
    """'a, b and c' / 'a, b aur c'."""
    word = " aur " if (norm(lang) if lang else current()) == "hinglish" else " and "
    return ", ".join(parts[:-1]) + (word if len(parts) > 1 else "") + parts[-1]


def label(text: str) -> str:
    """A button label in the current language (the reply text a button sends stays English: code matches it)."""
    if current() != "hinglish":
        return text
    if text in LABELS:
        return LABELS[text]
    if text.startswith("Keep "):
        return f"{text[5:]} rakhein"
    return text


LABELS = {
    "Cancel request": "Request cancel karein",
    "Yes, send for approval": "Haan, approval ke liye bhejein",
    "Yes, send to procurement": "Haan, procurement ko bhejein",
    "Ask procurement": "Procurement se poochein",
    "Describe again": "Dobara bataunga",
    "Choose a later date": "Baad ki date chunein",
    "Use this request": "Yahi request use karein",
    "Start a new one": "Nayi request shuru karein",
    "Send for approval": "Approval ke liye bhejein",
}


def _t(en: str, hinglish: str) -> dict:
    return {"en": en, "hinglish": hinglish}


TEXTS = {
    # ---------------------------------------------------------------- answers the graph writes (respond)
    "chat.BLOCKED_INPUT": _t(
        "I can't help with that request. Please ask a question about company finance policies.",
        "Main is request mein madad nahi kar sakta. Please company ki finance policies ke baare mein sawaal poochiye."),
    "chat.GREETING": _t(
        "Hello! Ask me about company finance policies, for example travel limits or expense claims.",
        "Namaste! Mujhse company ki finance policies ke baare mein poochiye, jaise travel limits ya expense claims."),
    "chat.OUT_OF_SCOPE": _t(
        "I can only answer questions about company finance policies and documents.",
        "Main sirf company ki finance policies aur documents ke baare mein jawab de sakta hoon."),
    "chat.NO_EVIDENCE": _t(
        "I couldn't find a reliable answer in the finance documents you can access. Finance support can help with "
        "this.",
        "Aapke access wale finance documents mein mujhe iska pakka jawab nahi mila. Finance support isme madad kar "
        "sakta hai."),
    # Not shown on its own: api/chat.py turns NEEDS_HUMAN into the user_requested offer (esc.user_requested + offer)
    "chat.NEEDS_HUMAN": _t(
        "Sure, a finance support person can help with this.",
        "Zaroor, finance support ka koi member isme madad kar sakta hai."),
    "chat.SERVICE_ERROR": _t(
        "The assistant is temporarily unavailable. Please try again in a minute.",
        "Assistant abhi kuch der ke liye available nahi hai. Please ek minute baad dobara try kariye."),

    # ---------------------------------------------------------------- escalation offer (api/chat.py)
    "esc.offer": _t(
        " Would you like me to send this question to a finance support agent? They will reply in this chat.",
        " Kya main yeh sawaal finance support agent ko bhej doon? Woh isi chat mein jawab denge."),
    "esc.insufficient_evidence": _t(
        "I couldn't find a reliable answer in the finance documents you can access.",
        "Aapke access wale finance documents mein mujhe iska pakka jawab nahi mila."),
    "esc.validation_failed": _t(
        "I couldn't write an answer that I can fully back with the documents.",
        "Main aisa jawab nahi bana paaya jo documents se pakka confirm ho sake."),
    "esc.llm_unavailable": _t(
        "The assistant can't answer right now.",
        "Assistant abhi jawab nahi de sakta."),
    "esc.knowledge_unavailable": _t(
        "The finance documents can't be searched right now.",
        "Finance documents abhi search nahi ho pa rahe."),
    "esc.user_requested": _t(
        "Sure, a finance support person can help with this.",
        "Zaroor, finance support ka koi member isme madad kar sakta hai."),

    # ---------------------------------------------------------------- purchase dialog (p2p_agent.py)
    "p.unavailable": _t(
        "Purchase requests are unavailable right now. Please try again in a few minutes.",
        "Purchase requests abhi available nahi hain. Please kuch minute baad dobara try kariye."),
    "p.stopped": _t(
        "Okay, I have stopped this purchase request. Nothing was sent for approval.",
        "Theek hai, maine yeh purchase request rok di hai. Approval ke liye kuch nahi bheja gaya."),
    "p.not_understood": _t("Sorry, I could not read that. ", "Maaf kijiye, main yeh samajh nahi paaya. "),
    "p.raised_address": _t(
        "Your request {ticket} is already raised; finance support will update the address on the ticket.",
        "Aapki request {ticket} pehle hi raise ho chuki hai; finance support ticket par address update kar dega."),
    "p.nothing_sent": _t("Nothing was sent for approval.", "Approval ke liye kuch nahi bheja gaya."),
    "p.date_plain": _t("Please type a new date (for example 2 Dec) or say keep.",
                       "Please nayi date likhiye (jaise 2 Dec) ya keep boliye."),
    "p.keep_or_later": _t("Keep this date or choose a later one?", "Yahi date rakhein ya baad ki date chunein?"),
    "p.no_date_promise": _t(
        "Procurement shares the delivery time once they find a vendor; your wanted date is noted for them.",
        "Vendor milne par procurement delivery time batayega; aapki chahi hui date unke liye note kar li gayi hai."),
    "p.qty_number": _t("The quantity must be a number, such as 2.", "Quantity ek number honi chahiye, jaise 2."),
    "p.qty_positive": _t("The quantity must be more than 0.", "Quantity 0 se zyada honi chahiye."),
    "p.qty_decimals": _t("The quantity can have at most 3 decimals.",
                         "Quantity mein zyada se zyada 3 decimal ho sakte hain."),
    "p.need_by_format": _t("Please give the need-by date as a date, such as 2026-12-31.",
                           "Please need-by date ek date ki tarah dijiye, jaise 2026-12-31."),
    "p.need_by_past": _t("The need-by date must be today or later.", "Need-by date aaj ya uske baad ki honi chahiye."),
    "p.days": _t("{days} days", "{days} din"),
    "p.range": _t("{low} to {high}", "{low} se {high}"),
    "p.item_unclear_time": _t("The delivery time is known once the item is clear.",
                              "Item clear hone ke baad delivery time pata chalega."),
    "p.no_lead": _t(
        "No usual delivery time is on record for this item yet, so I cannot say whether {when} works.",
        "Is item ka usual delivery time abhi record mein nahi hai, isliye main nahi bata sakta ki {when} chalega ya "
        "nahi."),
    "p.too_soon": _t("{when} is too soon: usual delivery is {days}.",
                     "{when} bahut jaldi hai: usual delivery {days} mein hoti hai."),
    "p.tight": _t("{when} might be tight: usual delivery is {days}.",
                  "{when} thoda tight ho sakta hai: usual delivery {days} mein hoti hai."),
    "p.ok": _t("{when} should work: usual delivery is {days}.", "{when} chal jayega: usual delivery {days} mein hoti hai."),
    "p.usual_delivery": _t("Usual delivery takes {lead} after the order is placed.",
                           "Order ke baad usual delivery mein {lead} lagte hain."),
    "p.delivery_unknown": _t("The delivery time is known once the item and its vendors are clear.",
                             "Item aur uske vendors clear hone ke baad delivery time pata chalega."),
    "p.back_to_request": _t("{status}\n\nBack to your new request: {question}",
                            "{status}\n\nAapki nayi request par wapas: {question}"),
    "p.new_need_by": _t("Please tell me the new need-by date.", "Please nayi need-by date bataiye."),
    "p.date_warning": _t("Usual delivery takes {lead}; {date} may be too soon. {keep_or_later}",
                         "Usual delivery mein {lead} lagte hain; {date} shayad bahut jaldi hai. {keep_or_later}"),
    "p.date_reask": _t("{date} may be too soon (usual delivery {lead}). Keep it, or type a later date?",
                       "{date} shayad bahut jaldi hai (usual delivery {lead}). Yahi rakhein, ya baad ki date likhiye?"),
    "p.not_caught": _t("I did not catch that. ", "Main samajh nahi paaya. "),
    "p.noted_codes_date": _t("Noted {codes}; I will check the codes right after the date is settled.",
                             "{codes} note kar liye; date tay hote hi main codes check karunga."),
    "p.qty_updated": _t("Quantity updated to {quantity}.", "Quantity {quantity} kar di gayi hai."),
    "p.share_address": _t("Please share the new delivery address.", "Please naya delivery address bataiye."),
    "p.send_to_procurement": _t("Shall I send the request to procurement?", "Kya main request procurement ko bhej doon?"),
    "p.send_for_approval": _t("Shall I send the approval request?", "Kya main approval request bhej doon?"),
    "p.give_codes": _t("Please give the project code and task code.", "Please project code aur task code dijiye."),
    "p.pick_item": _t("Please pick one of the items.", "Please inmein se ek item chuniye."),
    "p.address_too_long": _t("The delivery address can have at most {max} characters. Please share it again.",
                             "Delivery address mein zyada se zyada {max} characters ho sakte hain. Please dobara "
                             "bataiye."),
    "p.address_invalid": _t("That address is not valid. Please share the new delivery address.",
                            "Yeh address sahi nahi hai. Please naya delivery address bataiye."),
    "p.address_updated": _t("Delivery address updated to {address}. {question}",
                            "Delivery address {address} kar diya gaya hai. {question}"),
    "p.tell_me": _t("Please tell me {missing}.", "Please {missing} bataiye."),
    "p.the_item": _t("the item", "item"),
    "p.the_quantity": _t("the quantity", "quantity"),
    "p.the_need_by": _t("the need-by date", "need-by date"),
    "p.need_by_only": _t("Please tell me the need-by date.", "Please need-by date bataiye."),
    "p.location_hint": _t(" You can also give a delivery location; otherwise the company's default address is used.",
                          " Aap delivery location bhi de sakte hain; warna company ka default address use hoga."),
    "p.found_items": _t("I found {n} items for \"{item}\". Which one do you need?",
                        "\"{item}\" ke liye mujhe {n} items mile. Aapko kaunsa chahiye?"),
    "p.please_check": _t("Please check: {problems}. {question}", "Please check kariye: {problems}. {question}"),
    "p.not_in_catalogue": _t(
        "I could not find \"{item}\" in the catalogue. Describe it in other words, or shall I ask procurement to "
        "source it?",
        "\"{item}\" catalogue mein nahi mila. Ise doosre shabdon mein bataiye, ya main procurement se ise mangwane ko "
        "kahoon?"),
    "p.offer_short": _t("Shall I ask procurement to source {item}?", "Kya main procurement se {item} mangwane ko kahoon?"),
    "p.sourcing_started": _t("Okay, I will ask procurement to source {item}. ",
                             "Theek hai, main procurement se {item} mangwane ko kahunga. "),
    "p.describe_again": _t("Please describe the item in other words.", "Please item ko doosre shabdon mein bataiye."),
    "p.the_spec": _t("the specification (size, model, brand or other details; say \"none\" if there are none)",
                     "specification (size, model, brand ya aur details; agar kuch nahi hai to \"none\" boliye)"),
    "p.the_wanted_date": _t("the date you want it by", "kis date tak chahiye"),
    "p.spec_date_only": _t("Please tell me the date you want it by.", "Please bataiye kis date tak chahiye."),
    "p.spec_note": _t(" The date is noted for procurement; no delivery date can be promised yet.",
                      " Date procurement ke liye note ho jayegi; abhi koi delivery date promise nahi ki ja sakti."),
    "p.noted_codes_details": _t("Noted {codes}; I will check the codes once the details are complete.",
                                "{codes} note kar liye; details poori hote hi main codes check karunga."),
    "p.give_missing": _t("Please give the {missing}.", "Please {missing} dijiye."),
    "p.project_code": _t("project code", "project code"),
    "p.task_code": _t("task code", "task code"),
    "p.wrong_code_suffix": _t(
        " If you are sure it is right, say so and I can connect you with finance support.",
        " Agar aapko pakka yakeen hai ki yeh sahi hai, to bataiye; main aapko finance support se jod sakta hoon."),
    "p.budget_hold_suffix": _t(" You can give the codes again once funds are arranged.",
                               " Funds ka intezaam hone par aap codes dobara de sakte hain."),
    "p.sent_as_asked": _t("{valid}\n\nYou asked me to send it for approval, so I did: {raised}",
                          "{valid}\n\nAapne approval ke liye bhejne ko kaha tha, isliye maine bhej diya: {raised}"),
    "p.reply_yes_or_cancel": _t("{question} Reply yes, or cancel.", "{question} Haan boliye, ya cancel kariye."),
    "p.follow_raised": _t(" You can follow it under My requests, or ask me for its status.",
                          " Aap ise My requests mein dekh sakte hain, ya mujhse iska status pooch sakte hain."),
    "p.rt_not_found": _t("I could not find {numbers} among your purchase requests.",
                         "Aapki purchase requests mein {numbers} nahi mila."),
    "p.none_raised_dialog": _t(
        "You have no raised purchase requests yet; the one we are working on is not raised yet.",
        "Aapki koi raised purchase request abhi nahi hai; jis request par hum kaam kar rahe hain woh abhi raise nahi "
        "hui hai."),
    "p.none_yet": _t("You have no purchase requests yet. You can start one by telling me what you need.",
                     "Aapki abhi koi purchase request nahi hai. Aapko kya chahiye, bataiye aur nayi request shuru ho "
                     "jayegi."),
    "p.cost_line": _t(
        " Cost {cost} (GST extra), usual delivery {days} days after the order. Please confirm it to send it for "
        "partner approval, or cancel.",
        " Cost {cost} (GST alag se), order ke baad usual delivery {days} din. Partner approval ke liye bhejne ke liye "
        "confirm kariye, ya cancel kariye."),
    "p.latest_update": _t(" Latest update: {body}", " Latest update: {body}"),
    "p.more_requests": _t("\nYou have {n} requests; all are on the My requests page.",
                          "\nAapki {n} requests hain; sab My requests page par hain."),
    "p.your_requests": _t("Your purchase requests:\n", "Aapki purchase requests:\n"),
    "p.partners_only": _t(
        "This list is for partners: it shows the projects a partner owns. To buy something for a project, ask the "
        "partner who owns it for the project and task code.",
        "Yeh list partners ke liye hai: isme partner ke apne projects dikhte hain. Kisi project ke liye kuch khareedna "
        "ho to us project ke partner se project aur task code lijiye."),
    "p.no_projects": _t("No projects are recorded with you as the owner.",
                        "Aapke naam par owner ke roop mein koi project record nahi hai."),
    "p.you_own": _t("You own {n} project{s}:\n", "Aapke {n} project{s} hain:\n"),
    "p.no_tasks": _t("no tasks", "koi task nahi"),
    "p.closed_task": _t(" (closed)", " (band)"),
    # P5b: waiting for the partner, the same order again
    "p.kept_codes": _t(
        "Okay, I have kept your request: {draft}. Send me the project code and task code here any time.",
        "Theek hai, maine aapki request rakh li hai: {draft}. Project code aur task code kabhi bhi yahin bhej dijiye."),
    "p.kept_confirm": _t(
        "Okay, I have kept your request: {draft}. Reply yes here any time to send it for approval.",
        "Theek hai, maine aapki request rakh li hai: {draft}. Approval ke liye bhejna ho to kabhi bhi yahin haan likh "
        "dijiye."),
    "p.earlier_offer": _t(
        "Your earlier request from {day} (not sent for approval): {draft}. Shall I use it again?",
        "Aapki pichli request ({day} ki, approval ke liye nahi bheji gayi): {draft}. Kya ise dobara use karoon?"),
    "p.earlier_short": _t("Shall I use your earlier request again: {draft}?",
                          "Kya aapki pichli request dobara use karoon: {draft}?"),
    "p.no_earlier": _t("I could not find an earlier purchase request from the last {days} days.",
                       "Pichle {days} din mein mujhe aapki koi pichli purchase request nahi mili."),
    "p.date_passed": _t("The earlier need-by date ({date}) has passed.", "Pichli need-by date ({date}) nikal chuki hai."),
    "p.started_elsewhere": _t("This request was started again in a newer chat. Please continue there.",
                              "Yeh request ek nayi chat mein dobara shuru ho chuki hai. Please wahin aage badhiye."),
    "p.line_delivery": _t("delivery to {address}", "delivery {address} mein"),
    "p.line_need_by": _t("need-by {date}", "need-by {date}"),
    "p.line_item": _t("the item", "item"),
}

STATUS_WORDS = {
    "new": _t("new", "nayi"),
    "awaiting_procurement": _t("waiting for procurement to source it", "procurement ke source karne ka intezaar"),
    "awaiting_requester_confirmation": _t("waiting for you to confirm the cost", "aapke cost confirm karne ka intezaar"),
    "awaiting_partner_approval": _t("waiting for partner approval", "partner approval ka intezaar"),
    "awaiting_vendor_details": _t("waiting for vendor details from procurement",
                                  "procurement se vendor details ka intezaar"),
    "in_progress": _t("in progress", "chal rahi hai"),
    "pending": _t("pending (waiting for you or the vendor)", "pending (aapka ya vendor ka intezaar)"),
    "closed": _t("closed", "band"),
    "cancelled": _t("cancelled", "cancel ho gayi"),
}


def status_word(status: str) -> str:
    words = STATUS_WORDS.get(status)
    return words[current()] if words else status

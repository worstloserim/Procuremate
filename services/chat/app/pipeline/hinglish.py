"""Plain-code fallbacks for Hindi/Hinglish purchase messages (P1.5 manual-test fix D4).

The extraction prompt already teaches the model these words; these rules only fill a gap when the model returns
nothing for them, so "24 tarik tk chahiye" never loses its date. Fixed rules, same answer every time.
"""
import re
from datetime import date, timedelta

# Day of the month (E2b): "24 tarik", "30 tk", "30 tak", "30th tak", or an ordinal after by/till/until/before.
# A bare ordinal is never a date: "5th floor", "4th cross", "2nd main road" are addresses.
DAY_OF_MONTH = re.compile(r"\b(\d{1,2})\s*(?:st|nd|rd|th)?\s*(?:tarik|tarikh|tareekh|tareek|tariq|tk|tak)\b",
                          re.IGNORECASE)
DAY_AFTER_BY = re.compile(r"\b(?:by|till|until|before)\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)\b", re.IGNORECASE)
MONTH_NUMBERS = {m: n for n, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\b", re.IGNORECASE)   # 30th Nov, 2 Dec
MONTH_DAY = re.compile(rf"\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", re.IGNORECASE)              # Dec 2
RELATIVE = [
    (re.compile(r"\b(parso|parson)\b", re.IGNORECASE), 2),
    (re.compile(r"\b(kal|tomorrow)\b", re.IGNORECASE), 1),       # in a need-by sentence "kal" means tomorrow
    (re.compile(r"\b(agle|next)\s+(hafte|hafta|week)\b", re.IGNORECASE), 7),
]
DELIVERY_QUESTION = re.compile(
    r"(kab\s+tak|kab\s+aa|kitne\s+din|kitna\s+time|aa\s+jaye?g[ae]|aa\s+jayg[ae]|mil\s+jaye?g[ae]|how\s+long|"
    r"when\s+will\s+(it|my\s+order)|delivery\s+time"
    # P1.6: "will it arrive by X?" in other words
    r"|\baa\s+j\w*g[ae]\b|\bmil\s+(?:j\w*g[aei]|sak\w*|sk\w*|pa\w*g[aei])\b"       # aa jyga, mil jyga, mil skte, mil payega
    r"|\b(?:can|could)\s+i\s+(?:get|have|receive)\b[^.?!]*\b(?:by|before|till|until)\b"   # can I get it by 5 Dec?
    r"|\b(?:get|have|receive)\s+(?:it|them|this|these|that|those)\s+(?:by|before|till|until)\b"
    r"|\b(?:arrive|reach)\s+(?:by|before|till|until)\b"                              # arrive by Friday?
    # will it arrive / can it be delivered / will the laptops come ("deliver by 22nd" is an instruction, not this)
    r"|\b(?:will|would|can|could)\s+(?:it|they|this|these|the\s+\w+)\s+(?:be\s+)?(?:arrive|come|reach|delivered|"
    r"here)\b)", re.IGNORECASE)

# P1.6: weekdays, English and Hindi. "iss friday tak", "this Friday", "by friday", "next friday", "shukravar tak".
WEEKDAYS = {name: n for n, names in enumerate((
    ("monday", "mon", "somvar", "somwar"), ("tuesday", "tue", "tues", "mangalvar", "mangalwar"),
    ("wednesday", "wed", "budhvar", "budhwar"), ("thursday", "thu", "thur", "thurs", "guruvar", "guruwar",
                                                 "veervar", "brihaspativar"),
    ("friday", "fri", "shukravar", "shukrawar"), ("saturday", "shanivar", "shaniwar"),   # no "sat": "sat tak" = till 7
    ("sunday", "ravivar", "raviwar", "itvar", "itwar"))) for name in names}             # no "sun": "listen" in Hindi
_WEEKDAY = "(" + "|".join(sorted(WEEKDAYS, key=len, reverse=True)) + ")"
WEEKDAY_NEXT = re.compile(rf"\b(?:next|agle|agla|agli)\s+{_WEEKDAY}\b", re.IGNORECASE)
WEEKDAY_THIS = re.compile(rf"(?:\b(?:this|iss|is|es|coming|by|till|until|before)\s+{_WEEKDAY}\b"
                          rf"|\b{_WEEKDAY}\s+(?:tak|tk|ko)\b)", re.IGNORECASE)


def coming_weekday(weekday: int, today: date) -> date:
    """'this/iss Friday' = the coming Friday; today counts (owner decision, 25 Nov)."""
    return today + timedelta(days=(weekday - today.weekday()) % 7)


def next_week_weekday(weekday: int, today: date) -> date:
    """'next/agle Friday' = the Friday of the next calendar week, Monday to Sunday (owner decision, 25 Nov).
    Said on a Friday, "next Monday" is the coming Monday."""
    return today + timedelta(days=7 - today.weekday() + weekday)


def week_calendar(today: date) -> str:
    """The same rule as plain dates for the extraction prompt, so the model and this file never disagree."""
    names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    this = ", ".join(f"{names[d]} {coming_weekday(d, today).isoformat()}" for d in range(7))
    nxt = ", ".join(f"{names[d]} {next_week_weekday(d, today).isoformat()}" for d in range(7))
    return f'"this/iss <day>" (the coming one, today counts): {this}. "next/agle <day>" (next calendar week): {nxt}.'


def weekday_date(text: str, today: date) -> date | None:
    """A weekday phrase in the text: 'this/iss friday', 'friday tak', 'by friday' (coming one) or
    'next/agle friday' (next calendar week); None when there is none."""
    match = WEEKDAY_NEXT.search(text)
    if match:
        return next_week_weekday(WEEKDAYS[match.group(1).lower()], today)
    match = WEEKDAY_THIS.search(text)
    if not match:
        return None
    name = next(g for g in match.groups() if g)
    return coming_weekday(WEEKDAYS[name.lower()], today)


def _month_day(today: date, day: int, months_ahead: int) -> date | None:
    month = today.month - 1 + months_ahead
    try:
        return date(today.year + month // 12, month % 12 + 1, day)
    except ValueError:
        return None


def _with_month(today: date, day: int, month: int) -> date | None:
    """'30th Nov' -> 30 Nov this year, or next year when it has passed."""
    for year in (today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            return None
        if d >= today:
            return d
    return None


def _day_only(today: date, day: int) -> date | None:
    """'24 tarik' -> the 24th of this month, or of next month when that day has passed."""
    if not 1 <= day <= 31:
        return None
    this_month = _month_day(today, day, 0)
    if this_month and this_month >= today:
        return this_month
    return _month_day(today, day, 1)


def need_by_date(text: str, today: date, *, relative: bool = True) -> date | None:
    """An explicit date in the text ("30th Nov", "2 Dec", "24 tarik", "30 tk", "by 30th"), else (relative=True)
    a weekday ("iss friday tak", P1.6), kal / parso / agle hafte. relative=False reads explicit dates only (used
    once the date is settled, where
    "kal tak codes bhejta hu" is not a new need-by date)."""
    match = DAY_MONTH.search(text)
    if match:
        return _with_month(today, int(match.group(1)), MONTH_NUMBERS[match.group(2).lower()[:3]])
    match = MONTH_DAY.search(text)
    if match:
        return _with_month(today, int(match.group(2)), MONTH_NUMBERS[match.group(1).lower()[:3]])
    match = DAY_OF_MONTH.search(text) or DAY_AFTER_BY.search(text)
    if match:
        return _day_only(today, int(match.group(1)))
    if relative:
        weekday = weekday_date(text, today)
        if weekday:
            return weekday
        for pattern, days in RELATIVE:
            if pattern.search(text):
                return today + timedelta(days=days)
    return None


def readable_date(d: date, today: date) -> str:
    """'27 Nov (this Friday)', '26 Nov (tomorrow)', '5 Dec'; the year only when it is not this year."""
    text = f"{d.day} {d:%b}" + ("" if d.year == today.year else f" {d.year}")
    ahead = (d - today).days
    if ahead == 0:
        return f"{text} (today)"
    if ahead == 1:
        return f"{text} (tomorrow)"
    if 1 < ahead < 7:
        return f"{text} ({'this' if d.weekday() > today.weekday() else 'next'} {d:%A})"
    return text


STATUS_QUESTION = re.compile(
    r"(\bstatus\b|\bany\s+update\b|\bupdate\s+on\s+my\b|\bwhere\s+is\s+my\s+(request|order|ticket)\b|\bRT\d{7}\b|"
    r"\bkya\s+hua\b|\bkahan\s+tak\s+(pahuncha|pohcha|pahucha|pohncha)\b)", re.IGNORECASE)
DATE_WORD = re.compile(r"\b(date|tarik|tarikh|tareekh|din|day)\b", re.IGNORECASE)


def asks_status(text: str) -> bool:
    """A question about requests already raised: 'What is the status of my request?', 'uska kya status h',
    'kya hua mere request ka', an RT number. ('kya mera order aa jayega' is a delivery-time question.)"""
    return bool(STATUS_QUESTION.search(text))


def wants_later_date(text: str) -> bool:
    """Bug F: after the date was settled, a 'later' reply reopens it only with a date word
    ('mujhe later date pr chahiye'), so "I'll share the codes later" does not."""
    return date_choice(text) == "later" and bool(DATE_WORD.search(text))


KEEP_WORDS = re.compile(r"\b(keep|keep it|same date|ok keep|okay keep|theek hai|thik hai|chalega|yahi date)\b",
                        re.IGNORECASE)
LATER_WORDS = re.compile(r"\b(later|later one|choose a later date|aage wali|aage ki date|baad ki date|baad wali)\b",
                         re.IGNORECASE)
NEGATION = re.compile(r"\b(nahi|nahin|na|no|not|don't|dont|mat)\b", re.IGNORECASE)
MONTHS = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b", re.IGNORECASE)


def date_choice(text: str) -> str | None:
    """A reply to the lead-time warning (P1.5 bug E): "later", "keep", or None (read it with the model).
    - later words win over keep words ("later one", "aage wali").
    - a negation never gives "keep" ("yahi date nahi chahiye" -> None).
    - a digit or a month name never gives "keep": the reply may hold a new date ("theek hai, 2 Dec kar do").
    Bare "ok" is not a keep ("okh, should i share the project code")."""
    if LATER_WORDS.search(text):
        return "later"
    if NEGATION.search(text) or re.search(r"\d", text) or MONTHS.search(text):
        return None
    return "keep" if KEEP_WORDS.search(text) else None


def asks_delivery_time(text: str) -> bool:
    """'kya mera order aa jayga', 'kab tak aayega', 'how long will it take'; P1.6: 'kya mujhe vo iss friday tak
    mil skte h', '30 tk mil jyga?', 'can I get it by 5 Dec?', 'will it arrive by Friday?'."""
    return bool(DELIVERY_QUESTION.search(text))


# ---------------------------------------------------------------- P2.4 fix B: a go-ahead in the same message
# "if the project code is correct then send for approval", "bhej do", "send it": the requester already said yes.
# Plain code, no model (a money step must give the same answer every time).
GO_PHRASES = re.compile(
    r"\b(go\s+ahead|bhej\s*do|bhej\s*dijiye|bhej\s*dena|bhejdo|bhejo|send\s+it(?!\s+to\b)|send\s+karo|"
    r"send\s+kar\s*do|raise\s+it|proceed)\b", re.IGNORECASE)
SEND_WORDS = {"send", "sent", "submit", "forward", "raise", "bhej", "bhejo", "bhejna", "bhejiye"}
# Owner addition 1 (28 Nov): a typo of "send" counts ONLY right before an approval word ("end for approval");
# "end this chat" never raises a ticket.
SEND_TYPOS = {"end", "sned", "snd", "semd", "sendd", "sen", "sedn", "seend"}
APPROVAL_WORDS = ("approval", "approve")
FILLER_BETWEEN = {"for", "it", "the", "to", "ke", "liye", "ki", "this", "my", "request", "partner"}
# Unclear words never count as a yes; a negation never does either. "na" is NOT a negation here ("bhej do na").
UNCLEAR = re.compile(r"\b(maybe|may\s+be|perhaps|shayad|dekhte|dekhenge|dekhta|soch\w*|not\s+sure|later|baad\s+m\w*|"
                     r"wait|ruk\w*|if\s+possible)\b|\?", re.IGNORECASE)
GO_NEGATION = re.compile(r"\b(nahi|nahin|not|don'?t|do\s+not|mat|never|no)\b", re.IGNORECASE)


# ---------------------------------------------------------------- P5b (owner decisions 2 Dec): waiting, same order
# Plain-code fallbacks next to the model's intents "wait" and "reuse" (the model may read these as "continue").
WAIT_PHRASES = re.compile(
    r"\b(let\s+me|i\s+will|i'll|will)\s+(check|confirm|ask|discuss|find\s+out|get\s+back)\b"
    r"|\b(check|confirm|ask|discuss|talk)\w*\s+(with|to)\s+(my\s+|the\s+)?(partner|manager|boss|team)\b"
    r"|\b(partner|manager|boss|sir|madam|unse|usse|inse)\s+(se|ko)\s+(puch|pooch|baat|confirm|check|code)\w*"
    r"|\b(puch|pooch|baat\s+kar)\w*\s+(ke|kar|kr|ke\s+bata\w*)\b"
    r"|\bcodes?\s+(le|la|lek|leke|lekar|leta|leti|laake|baad|later|bhej\w*|send|share)\w*"
    r"|\b(baad|thodi\s+der)\s+(m|me|mein|main)\s+(bata|bhej|de)\w*"
    r"|\b(send|share|give)\s+(you\s+)?(the\s+)?codes?\s+later\b", re.IGNORECASE)
BACK_WORDS = re.compile(
    r"\b(same|wahi|vahi|vhi|wohi|vohi|upar|upr|uppar|above|pehle|pahle|phle|pehla|pichla|pichhla|pichli|"
    r"dubara|dobara|again|earlier|previous|last\s+time)\b", re.IGNORECASE)
ORDER_WORDS = re.compile(
    r"\b(order|request|item|saman|samaan|maal|address|quantity|qty|details?|wala|wali|btaya|bataya|btayi|batayi|"
    r"told|gave|given|diya|di)\b", re.IGNORECASE)


def waits_for_someone(text: str) -> bool:
    """'let me check with partner for it', 'partner se puch ke batata hu', 'code leke bhejta hu': the requester
    will come back with the codes or the go-ahead (no code in the message)."""
    return bool(WAIT_PHRASES.search(text)) and not GO_NEGATION.search(text)


def refers_back(text: str, *, strict: bool = True) -> bool:
    """'same order again', 'dubara se same order', 'jo upr address aur quantity btayi thi vhi h'. strict: a back
    word AND an order word; not strict (the bot just offered the earlier request): a back word is enough.
    A negation never counts ("same nahi"). "na" is not a negation here ("vahi h na")."""
    if GO_NEGATION.search(text) or not BACK_WORDS.search(text):
        return False
    return not strict or bool(ORDER_WORDS.search(text))


# ---------------------------------------------------------------- what is not a purchase (owner decisions 2 Dec)
# Tickets (travel), hotels, cabs, car hire, food and anything for a friend, family or personal use are never P2P
# purchase items: the travel and expense policy answers them. Whole words, any case. "ticket" alone is NOT enough
# (our own requests are RT tickets: "ticket raise kar do"); it counts only with a travel word or a city.
NOT_PURCHASE = re.compile(
    r"\b(flights?|hotels?|cabs?|taxis?|uber|car\s+hire|car\s+rental|rent\s+a\s+car|food|lunch|dinner|breakfast|"
    r"meals?|pizza|friends?|dost|family|parivar|relatives?|personal)\b", re.IGNORECASE)
TICKET = re.compile(r"\btickets?\b", re.IGNORECASE)
TRAVEL_WORDS = re.compile(
    r"\b(flight|flights|train|trains|bus|movie|air|airline|rail|railway|book|booking|journey|travel|trip|"
    r"irctc|plane)\b", re.IGNORECASE)
CITIES = re.compile(
    r"\b(delhi|mumbai|bombay|bangalore|bengaluru|chennai|madras|kolkata|calcutta|pune|hyderabad|ahmedabad|jaipur|"
    r"lucknow|goa|noida|gurgaon|gurugram|chandigarh|kochi|cochin|indore|bhopal|patna|nagpur|surat|varanasi|"
    r"agra|amritsar|dehradun|shimla|manali|udaipur|mysore|mysuru|coimbatore|vizag|visakhapatnam|bhubaneswar|"
    r"guwahati|ranchi|raipur|kanpur|ludhiana|nashik|vadodara|rajkot|srinagar|jammu)\b", re.IGNORECASE)


# Words of OUR tickets (RT requests). Delivery addresses are cities too, so "ticket" + a city counts as travel only
# when none of these is in the message (owner fix 2 Dec). Travel words count either way.
OWN_TICKET_WORDS = re.compile(r"\b(raise|raised|number|status|approval|RT\d{7})\b", re.IGNORECASE)


def not_a_purchase(text: str | None) -> bool:
    """'train ticket', 'flight ka ticket book kar do', 'Delhi ki ticket chahiye', 'airport ke liye cab', 'pizza',
    'mere friend ke liye' -> True. 'ticket raise kar do', 'mera ticket number kya hai', 'Delhi office ke liye 2 laptop
    chahiye, ticket raise kar do', 'laptop', 'AC repair' -> False."""
    text = text or ""
    if NOT_PURCHASE.search(text):
        return True
    if not TICKET.search(text):
        return False
    if TRAVEL_WORDS.search(text):
        return True
    return bool(CITIES.search(text)) and not OWN_TICKET_WORDS.search(text)


# ---------------------------------------------------------------- language fallback (owner decision 2 Dec)
# Clear Hinglish words. English words that also look like this are left out (do, to, me, main, ho).
HINGLISH_WORDS = frozenset("""
kya hai h hain mujhe muje kr krna karna krni karni kar karo toh liye k chahiye chaiye mera mere meri hu hoon nahi
nahin nhi aaj kal kaise kitna kitne kitni kab kahan kyu kyun ki ka ke mein se raha rha rahi rhi wala wali baat bhi
aur kuch tak tk skta sakta sakte skte hoga hogi jana dijiye bataiye batao
""".split())


def looks_hinglish(text: str | None) -> bool:
    """At least 2 different clear Hinglish words ("aaj cricket score kya hai" -> True; "What is the hotel limit in
    Mumbai?" -> False). Only ever turns "en" into "hinglish", never the other way."""
    words = set(re.findall(r"[a-z]+", (text or "").casefold()))
    return len(words & HINGLISH_WORDS) >= 2


def _approval_like(word: str) -> bool:
    """'approval', 'aproval', 'approvel', 'approve' (typos allowed); 'approach' is not."""
    from difflib import SequenceMatcher
    if len(word) < 6:
        return False
    return any(SequenceMatcher(None, word, target).ratio() >= 0.8 for target in APPROVAL_WORDS)


def go_ahead(text: str) -> bool:
    """True when the message itself says to send the request for approval (P2.4 fix B)."""
    if UNCLEAR.search(text) or GO_NEGATION.search(text):
        return False
    if GO_PHRASES.search(text):
        return True
    words = re.findall(r"[a-z']+", text.casefold())
    for i, word in enumerate(words):
        if word not in SEND_WORDS and word not in SEND_TYPOS:
            continue
        nxt = [w for w in words[i + 1:i + 5] if w not in FILLER_BETWEEN][:1]   # the next real word
        if nxt and _approval_like(nxt[0]):
            return True
    return False

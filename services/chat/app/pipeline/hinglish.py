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
    r"when\s+will\s+(it|my\s+order)|delivery\s+time)", re.IGNORECASE)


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
    kal / parso / agle hafte. relative=False reads explicit dates only (used once the date is settled, where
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
        for pattern, days in RELATIVE:
            if pattern.search(text):
                return today + timedelta(days=days)
    return None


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
    """'kya mera order aa jayga', 'kab tak aayega', 'how long will it take'."""
    return bool(DELIVERY_QUESTION.search(text))

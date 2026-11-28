"""Inbound vendor email, plain code (Batch P2.2; docs/P2P_DESIGN.md sections 10, 12; owner decisions 27 Nov).
Vendor text and PDFs are untrusted data: nothing here runs, opens or follows anything inside them.

  find_reference()     "RT0000012 / V0003" from the form or a subject line (the RFQ subject carries it, P2.1)
  sender_ok()          A5: company domain -> the domain must match the vendor's quote email; public mail domain
                       (gmail.com ...) -> the whole address must be the quote email
  mask_bank_details()  A2: bank details are never stored or shown; the line is replaced, and the caller flags
                       "bank_details_sent" for the agent
  read_pdf()           size limit, PDF type check (magic bytes), page limit, text only. Encrypted / unreadable /
                       scanned (no text) PDFs are accepted but marked, so the quote goes to "needs review"
                       (no OCR in this batch)
"""
import hashlib
import io
import logging
import re
from dataclasses import dataclass

log = logging.getLogger("p2p.inbound")

REFERENCE_RE = re.compile(r"\b(RT\d{7})\s*/\s*([A-Z0-9][A-Z0-9_-]{0,29})\b", re.IGNORECASE)
PDF_MAGIC = b"%PDF-"
BANK_NOTE = "[bank details removed]"

# A line that carries bank details: keywords, an IFSC code, SWIFT/IBAN, a UPI id. "payment by bank transfer" is
# not bank details (no account data), so plain "bank" alone does not match.
_BANK_LINE = re.compile(
    r"\bifsc\b|(?-i:\b[A-Z]{4}0[A-Z0-9]{6}\b)|\ba/?c\.?\s*(?:no|number|#)|\baccount\s*(?:no|number|#|holder)"
    r"|\bacct\.?\s*(?:no|number|#)|\bbeneficiary\b|\bswift\b|\biban\b|\bupi\s*(?:id)?\s*[:\-]"
    r"|\bbank\s*(?:details|account|a/c|name|branch)\b"
    r"|\b[\w.-]+@(?:ok)?(?:sbi|hdfc|icici|axis|ybl|paytm|upi|ibl|apl)(?![\w.])",
    re.IGNORECASE)


def find_reference(text: str | None) -> tuple[str, str] | None:
    """('RT0000012', 'V0003') or None. Upper case, as ticket numbers and vendor codes are stored."""
    match = REFERENCE_RE.search(text or "")
    return (match.group(1).upper(), match.group(2).upper()) if match else None


# P2.5: a reply to a PO email carries "PO/2026-27/00001 / RT0000012" (the PO number may itself hold slashes, so the
# RT number after the LAST " / " is the ticket and everything before it is the PO number).
PO_REFERENCE_RE = re.compile(r"^\s*(?:re:\s*)?(?:purchase\s+order\s+)?(\S.*?)\s*/\s*(RT\d{7})\s*$", re.IGNORECASE)


def find_po_reference(text: str | None) -> tuple[str, str] | None:
    """('PO/2026-27/00001', 'RT0000012') or None. An RFQ reference ('RT0000012 / V0003') is never a PO reference."""
    if find_reference(text):
        return None
    match = PO_REFERENCE_RE.match(text or "")
    if not match or not match.group(1).strip("/ "):
        return None
    return match.group(1).strip(), match.group(2).upper()


def clean_text(text: str | None) -> str:
    """No NUL characters (PostgreSQL text cannot hold them), Windows line ends made plain."""
    return (text or "").replace("\x00", "").replace("\r\n", "\n").strip()


def mask_bank_details(text: str) -> tuple[str, bool]:
    """(text with every bank-details line replaced, found?)."""
    found, lines = False, []
    for line in text.split("\n"):
        if _BANK_LINE.search(line):
            found = True
            lines.append(BANK_NOTE)
        else:
            lines.append(line)
    return "\n".join(lines), found


# P3.1 (owner 28 Nov): "please note our NEW bank account", "bank details have changed" -> only flagged for the agent;
# a bank change is never accepted by email (section 6). Read on the raw text, before the masking.
_BANK_CHANGE = re.compile(
    r"\b(?:change[ds]?|new|updated?|revised|different)\b[^.\n]{0,40}\b(?:bank|account|a/c|ifsc|beneficiary)\b"
    r"|\b(?:bank|account|a/c|ifsc|beneficiary)\b[^.\n]{0,40}\b(?:change[ds]?|updated|revised)\b",
    re.IGNORECASE)


def bank_change_requested(text: str | None) -> bool:
    return bool(_BANK_CHANGE.search(text or ""))


def _domain(address: str) -> str:
    return address.rsplit("@", 1)[-1].strip().lower()


def sender_ok(from_address: str, quote_email: str | None, public_domains: set[str]) -> bool:
    """A5 (owner decision 27 Nov). Section 12: quotes are accepted only from the vendor's registered email."""
    sender, registered = (from_address or "").strip().lower(), (quote_email or "").strip().lower()
    if "@" not in sender or "@" not in registered:
        return False
    if _domain(registered) in public_domains or _domain(sender) in public_domains:
        return sender == registered
    return _domain(sender) == _domain(registered)


@dataclass
class PdfResult:
    sha256: str
    size: int
    pages: int | None
    text: str
    problem: str | None   # encrypted | too_many_pages | unreadable | no_text


class PdfRefused(ValueError):
    """Not accepted at all (too large, not a PDF): the reply is refused with a clear message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def check_pdf(raw: bytes, *, file_name: str, max_mb: int) -> None:
    if not raw:
        raise PdfRefused("empty_file", "The PDF file is empty.")
    if len(raw) > max_mb * 1024 * 1024:
        raise PdfRefused("file_too_large", f"The PDF can be at most {max_mb} MB.")
    if not file_name.lower().endswith(".pdf") or not raw.startswith(PDF_MAGIC):
        raise PdfRefused("not_pdf", "Only PDF files can be attached (the file is not a PDF).")


def read_pdf(raw: bytes, *, max_pages: int) -> PdfResult:
    """Text only (pypdf). pypdf does not run scripts or open links; we only read the page text."""
    from pypdf import PdfReader

    digest, size = hashlib.sha256(raw).hexdigest(), len(raw)
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            return PdfResult(digest, size, None, "", "encrypted")
        pages = len(reader.pages)
        if pages > max_pages:
            return PdfResult(digest, size, pages, "", "too_many_pages")
        text = clean_text("\n".join(page.extract_text() or "" for page in reader.pages))
    except Exception as error:  # pypdf raises many types for broken files
        log.info("pdf_unreadable", extra={"error_type": type(error).__name__})
        return PdfResult(digest, size, None, "", "unreadable")
    return PdfResult(digest, size, pages, text, None if text else "no_text")

"""The purchase order PDF (docs/P2P_DESIGN.md section 4 stage 8; Batch P2.4, owner decision Q1, 28 Nov).

One public function: render_po_pdf(doc) -> bytes. The rest of P2P only knows this function and the PoDocument
below, so the writer can later be swapped for a library (fpdf2) without touching the supervisor.

No PDF library is installed for WRITING (pypdf only reads), so this is a small writer of plain PDF 1.4:
  - A4 pages, the two standard fonts every PDF reader has (Helvetica and Helvetica-Bold, WinAnsi encoding).
    Nothing is embedded, nothing runs: no scripts, no links, no forms.
  - Helvetica has no rupee sign, so amounts print as "INR 1,20,000.00"; characters outside Latin-1 print as "?".
  - The same document gives the same bytes (no timestamps inside), so its sha256 is stable.
It never prints bank details: PoDocument has no field for them (vendors have no bank columns, section 12).
"""
import textwrap
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

PAGE_W, PAGE_H = 595, 842            # A4 in points
LEFT, RIGHT, TOP, BOTTOM = 50, 545, 800, 60
REGULAR, BOLD = "F1", "F2"


@dataclass(frozen=True)
class PoLineDoc:
    description: str
    item_code: str | None
    quantity: Decimal
    unit: str
    unit_price: Decimal
    gst_percent: Decimal
    amount_excl_gst: Decimal
    gst_amount: Decimal
    total_incl_gst: Decimal


@dataclass(frozen=True)
class PoDocument:
    po_number: str
    po_date: date
    ticket_number: str
    company: dict                    # legal_name, gstin, billing_address
    delivery_address: str
    vendor: dict                     # vendor_code, name, address, gstin
    lines: list[PoLineDoc]
    amount_excl_gst: Decimal
    gst_amount: Decimal
    total_incl_gst: Decimal
    payment_terms: str
    delivery_days: int
    deliver_by: date
    requested_by: date
    penalty_pct_per_day: Decimal
    max_penalty_pct: Decimal
    grace_days: int
    penalty_source: str              # vendor | default
    reference: str                   # "PO/2026-27/00001 / RT0000012": the vendor replies with it in the subject
    notes: list[str] = field(default_factory=list)
    revision: int = 0                # C3: 0 = the original (renders exactly as before); n = "PO/... Rev n"
    amendment_note: str | None = None   # C3: "Amendment 1: ... Replaces Rev 0."

    @property
    def shown_number(self) -> str:
        return f"{self.po_number} Rev {self.revision}" if self.revision else self.po_number

    @property
    def date_amended(self) -> bool:
        """C3: Deliver by was changed by an amendment (no longer PO date + the quoted days)."""
        from datetime import timedelta
        return self.deliver_by != self.po_date + timedelta(days=self.delivery_days)


# ---------------------------------------------------------------- text helpers
def money(amount: Decimal) -> str:
    """Indian grouping with 2 decimals: 120000 -> 'INR 1,20,000.00'."""
    whole, _, paise = f"{Decimal(amount).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}".partition(".")
    sign = "-" if whole.startswith("-") else ""
    whole = whole.lstrip("-")
    head, tail, groups = whole[:-3], whole[-3:], []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return f"INR {sign}{','.join(groups + [tail])}.{paise}"


def number(value: Decimal) -> str:
    """2.000 -> '2', 18.00 -> '18', 2.5 -> '2.5'."""
    return format(Decimal(value).normalize(), "f")


def day(d: date) -> str:
    return d.strftime("%d %b %Y")


def penalty_start(deliver_by: date, grace_days: int) -> date:
    """Owner decision Q3 (28 Nov): the penalty counts from the day after Deliver by + grace days."""
    return deliver_by + timedelta(days=grace_days + 1)


def penalty_clause(doc: PoDocument) -> str:
    whose = "terms agreed with this vendor" if doc.penalty_source == "vendor" else "company standard terms"
    grace = (f"plus {doc.grace_days} grace day{'s' if doc.grace_days != 1 else ''} " if doc.grace_days else "")
    return (f"Late delivery ({whose}): if the goods are not delivered by the Deliver by date {day(doc.deliver_by)} "
            f"{grace}a penalty of {number(doc.penalty_pct_per_day)}% of the invoiced value (excluding GST) applies "
            f"for each day of delay, counted from {day(penalty_start(doc.deliver_by, doc.grace_days))}, up to a "
            f"maximum of {number(doc.max_penalty_pct)}% of the invoiced value. The penalty is deducted from the "
            "payment.")   # P4.1 (owner decision D1, 29 Nov): the base is the invoice's taxable value


# Helvetica character widths (1/1000 of the font size) for the characters that matter for right alignment;
# everything else counts as 556 (a digit), which is close enough for wrapping.
_WIDTHS = {**{c: 556 for c in "0123456789"}, ",": 278, ".": 278, " ": 278, "%": 889, "-": 333, "I": 278,
           "N": 722, "R": 722, "/": 278, "i": 222, "l": 222, "t": 278, "f": 278, "j": 222, "r": 333, "m": 833,
           "w": 722, "W": 944, "M": 833}


def _width(text: str, size: float, bold: bool = False) -> float:
    return sum(_WIDTHS.get(c, 556) for c in text) * size / 1000 * (1.05 if bold else 1)


def _pdf_text(text: str) -> bytes:
    """Escape for a PDF string; Latin-1 only (WinAnsi), anything else becomes '?'."""
    raw = text.replace("₹", "INR ").encode("cp1252", errors="replace")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


# ---------------------------------------------------------------- page building
class _Pages:
    def __init__(self) -> None:
        self.pages: list[list[bytes]] = []
        self.y = 0.0
        self._new_page()

    def _new_page(self) -> None:
        self.pages.append([])
        self.y = TOP

    def need(self, height: float) -> None:
        if self.y - height < BOTTOM:
            self._new_page()

    def text(self, x: float, y: float, s: str, *, size: float = 10, bold: bool = False) -> None:
        font = BOLD if bold else REGULAR
        self.pages[-1].append(b"BT /%s %.1f Tf %.2f %.2f Td (%s) Tj ET" % (font.encode(), size, x, y, _pdf_text(s)))

    def right(self, x_right: float, y: float, s: str, *, size: float = 10, bold: bool = False) -> None:
        self.text(x_right - _width(s, size, bold), y, s, size=size, bold=bold)

    def rule(self, y: float, x1: float = LEFT, x2: float = RIGHT) -> None:
        self.pages[-1].append(b"0.6 w %.2f %.2f m %.2f %.2f l S" % (x1, y, x2, y))

    def paragraph(self, s: str, *, size: float = 10, bold: bool = False, x: float = LEFT,
                  width: float = RIGHT - LEFT, gap: float = 4) -> None:
        chars = max(20, int(width / (size * 0.5)))
        for part in s.split("\n"):
            for line in textwrap.wrap(part, chars) or [""]:
                self.need(size + 3)
                self.y -= size + 3
                self.text(x, self.y, line, size=size, bold=bold)
        self.y -= gap

    def gap(self, h: float) -> None:
        self.y -= h


def _pairs(p: _Pages, rows: list[tuple[str, str]], x: float, label_w: float, width: float, start_y: float) -> float:
    """Label / value rows in a column; returns the lowest y used."""
    keep, p.y = p.y, start_y
    for label, value in rows:
        p.need(14)
        p.y -= 13
        p.text(x, p.y, label, size=9, bold=True)
        lines = textwrap.wrap(value or "-", max(10, int((width - label_w) / 4.6))) or ["-"]
        p.text(x + label_w, p.y, lines[0], size=9)
        for more in lines[1:]:
            p.y -= 12
            p.text(x + label_w, p.y, more, size=9)
    low, p.y = p.y, keep
    return low


def _build(doc: PoDocument) -> list[list[bytes]]:
    p = _Pages()
    c, v = doc.company, doc.vendor
    p.y -= 6
    p.text(LEFT, p.y, c.get("legal_name") or "", size=15, bold=True)
    p.right(RIGHT, p.y, "PURCHASE ORDER (AMENDED)" if doc.revision else "PURCHASE ORDER", size=15, bold=True)
    p.y -= 14
    p.text(LEFT, p.y, f"GSTIN: {c.get('gstin') or '-'}", size=9)
    p.gap(6)
    p.rule(p.y)

    top = p.y
    low1 = _pairs(p, [("PO number", doc.shown_number), ("PO date", day(doc.po_date)),
                      ("Ticket", doc.ticket_number)], LEFT, 70, 240, top)
    low2 = _pairs(p, [("Deliver by", day(doc.deliver_by)), ("Requested by", day(doc.requested_by)),
                      ("Delivery time", f"amended in Rev {doc.revision}" if doc.date_amended
                       else f"{doc.delivery_days} days after the PO date")], 310, 80, 235, top)
    p.y = min(low1, low2) - 10
    if doc.amendment_note:
        p.paragraph(doc.amendment_note, size=9.5, bold=True, gap=8)

    top = p.y
    p.text(LEFT, top - 12, "Billing address", size=10, bold=True)
    p.text(310, top - 12, "Vendor", size=10, bold=True)
    low1 = _pairs(p, [("", c.get("billing_address") or "-")], LEFT, 0, 240, top - 14)
    vendor_rows = [("", f"{v.get('name')} ({v.get('vendor_code')})"), ("", v.get("address") or "Address not on record")]
    if v.get("gstin"):
        vendor_rows.append(("", f"GSTIN: {v['gstin']}"))
    low2 = _pairs(p, vendor_rows, 310, 0, 235, top - 14)
    p.y = min(low1, low2) - 8
    p.paragraph("Deliver to", size=10, bold=True, gap=0)
    p.paragraph(doc.delivery_address, size=9, gap=8)

    # ---- line table
    cols = [("#", LEFT, "l"), ("Item", LEFT + 18, "l"), ("Qty", 255, "r"), ("Unit price", 318, "r"),
            ("GST %", 350, "r"), ("Excl. GST", 420, "r"), ("GST", 480, "r"), ("Total", RIGHT, "r")]
    p.need(40)
    p.rule(p.y)
    p.y -= 12
    for title, x, align in cols:
        (p.right if align == "r" else p.text)(x, p.y, title, size=8.5, bold=True)
    p.y -= 5
    p.rule(p.y)
    for i, line in enumerate(doc.lines, start=1):
        desc = line.description + (f" ({line.item_code})" if line.item_code else "")
        wrapped = textwrap.wrap(desc, 30) or [""]
        p.need(12 * len(wrapped) + 6)
        p.y -= 12
        values = [str(i), wrapped[0], f"{number(line.quantity)} {line.unit}", money(line.unit_price)[4:],
                  number(line.gst_percent), money(line.amount_excl_gst)[4:], money(line.gst_amount)[4:],
                  money(line.total_incl_gst)[4:]]
        for (title, x, align), value in zip(cols, values):
            (p.right if align == "r" else p.text)(x, p.y, value, size=8.5)
        for more in wrapped[1:]:
            p.y -= 11
            p.text(LEFT + 18, p.y, more, size=8.5)
    p.y -= 6
    p.rule(p.y)
    for label, amount, bold in (("Amount excluding GST", doc.amount_excl_gst, False),
                                ("GST", doc.gst_amount, False), ("Total including GST", doc.total_incl_gst, True)):
        p.need(14)
        p.y -= 13
        p.right(440, p.y, label, size=9.5, bold=bold)
        p.right(RIGHT, p.y, money(amount), size=9.5, bold=bold)
    p.text(LEFT, p.y, "Amounts in Indian rupees (INR).", size=8)
    p.gap(14)

    # ---- terms
    p.paragraph("Terms", size=11, bold=True, gap=2)
    p.paragraph(f"Payment terms: {doc.payment_terms}", size=9.5, gap=2)
    delivery = (f"amended in Rev {doc.revision}" if doc.date_amended
                else f"{doc.delivery_days} days after the PO date, as quoted")
    p.paragraph(f"Delivery: deliver by {day(doc.deliver_by)} ({delivery}). "
                f"The date requested by the employee is {day(doc.requested_by)}.", size=9.5, gap=2)
    p.paragraph(penalty_clause(doc), size=9.5, gap=2)
    for note in doc.notes:
        p.paragraph(note, size=9.5, gap=2)
    p.paragraph(f"Please confirm the delivery date by replying to the purchase order email with the reference "
                f"\"{doc.reference}\" in the subject. We never accept bank details by email.", size=9.5, gap=10)
    p.paragraph(f"For {c.get('legal_name') or ''}. This purchase order was issued through ProcureMate.", size=8.5)
    return p.pages


def _assemble(pages: list[list[bytes]], title: str) -> bytes:
    """Objects: 1 catalog, 2 page tree, 3 + 4 fonts, 5 info, then a page and its content stream per page."""
    objects: list[bytes] = []
    kids = " ".join(f"{6 + 2 * i} 0 R" for i in range(len(pages)))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    objects.append(b"<< /Title (%s) /Producer (ProcureMate P2P) >>" % _pdf_text(title))
    for i, commands in enumerate(pages):
        content = b"\n".join(commands)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
                       f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {7 + 2 * i} 0 R >>".encode())
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R /Info 5 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def render_po_pdf(doc: PoDocument) -> bytes:
    """The one entry point (owner decision Q1): a PoDocument in, the PDF bytes out."""
    return _assemble(_build(doc), f"Purchase order {doc.shown_number}")

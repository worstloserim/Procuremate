"""CSV import of master data (docs/P2P_DESIGN.md section 3: HR and finance load this data on the Data admin
pages). Python's own csv module, no new library.

All or nothing (A6):
  1. read the file (size, UTF-8 with or without BOM, header, row count)
  2. check EVERY row (fields, duplicates inside the file, lookups, partner check) and collect every error
  3. any error -> CsvInvalid with [{row, column, message}], nothing is written
  4. otherwise upsert by code inside one savepoint, then one p2p.master_data_imported event
Importing the same file again gives 0 created, 0 updated, N unchanged (rule 12: retries are safe).
Row numbers are spreadsheet line numbers (the header is line 1).
"""
import csv
import hashlib
import io
import logging
import uuid
from functools import partial

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.events.publisher import publish
from app.masterdata import fields as F
from app.masterdata import service as S
from app.settings import get_settings

log = logging.getLogger("p2p.masterdata")

COLUMNS = {
    "projects": ["project_code", "name", "partner_email", "status", "budget"],
    "tasks": ["project_code", "task_code", "name", "status"],
    "items": ["item_code", "name", "description", "unit", "category", "type", "status"],
    "vendors": ["vendor_code", "name", "contact_person", "quote_email", "accounts_email", "phone", "gstin", "pan",
                "address", "payment_terms_days", "status"],
    "vendor_items": ["vendor_code", "item_code", "latest_price", "lead_time_days", "warranty", "status"],
}
# Section 2: procurement adds vendors and item mappings; everything else is the data admin's.
EDITORS = {"projects": ("data_admin",), "tasks": ("data_admin",), "items": ("data_admin",),
           "vendors": ("data_admin", "procurement"), "vendor_items": ("data_admin", "procurement")}


class CsvInvalid(Exception):
    def __init__(self, errors: list[dict]) -> None:
        super().__init__(f"{len(errors)} problem(s) in the CSV file")
        self.errors = sorted(errors, key=lambda e: (e["row"], e["column"]))


def _error(row: int, column: str, message: str) -> dict:
    return {"row": row, "column": column, "message": message}


def template(entity: str) -> str:
    return ",".join(COLUMNS[entity]) + "\r\n"


def safe_file_name(name: str | None) -> str:
    """Only the last part of the name (no folders), at most 200 characters."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    return (base or "upload.csv")[:200]


def read_rows(entity: str, data: bytes) -> list[tuple[int, dict]]:
    settings = get_settings()
    if len(data) > settings.csv_max_bytes:
        raise CsvInvalid([_error(0, "", f"The file is larger than {settings.csv_max_bytes} bytes.")])
    try:
        text = data.decode("utf-8-sig")   # Excel adds a BOM; utf-8-sig removes it
    except UnicodeDecodeError:
        raise CsvInvalid([_error(0, "", "The file must be a UTF-8 CSV file.")]) from None

    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = [h.strip().lower() for h in next(reader, [])]
        if not any(header):
            raise CsvInvalid([_error(1, "", "The file is empty.")])
        expected = COLUMNS[entity]
        problems = [_error(1, c, "column is missing") for c in expected if c not in header]
        problems += [_error(1, h, "unknown column") for h in header if h not in expected]
        problems += [_error(1, h, "column appears twice") for h in set(header) if header.count(h) > 1]
        if problems:
            raise CsvInvalid(problems)

        rows, errors = [], []
        for values in reader:
            line = reader.line_num
            if not any(v.strip() for v in values):
                continue                       # blank line
            if len(rows) >= settings.csv_max_rows:
                raise CsvInvalid([_error(line, "", f"The file has more than {settings.csv_max_rows} rows.")])
            if len(values) != len(header):
                errors.append(_error(line, "", f"has {len(values)} values, the header has {len(header)}"))
                continue
            rows.append((line, dict(zip(header, values))))
    except csv.Error as error:
        raise CsvInvalid([_error(reader.line_num, "", f"The file is not valid CSV ({error}).")]) from None
    if errors:
        raise CsvInvalid(errors)
    if not rows:
        raise CsvInvalid([_error(2, "", "The file has no data rows.")])
    return rows


def _field_errors(row: int, error: F.Invalid, rename: dict | None = None) -> list[dict]:
    rename = rename or {}
    return [_error(row, rename.get(e.field, e.field), e.message) for e in error.errors]


def _duplicate(seen: dict, key, row: int, column: str, errors: list) -> bool:
    if key in seen:
        errors.append(_error(row, column, f"also appears in row {seen[key]}"))
        return True
    seen[key] = row
    return False


# ---------------------------------------------------------------- per entity: check rows, plan the writes
# Each checker returns (planned, errors). planned = [(row, async function that writes and returns the action)].

async def _check_projects(session, identity: IdentityClient, actor, rows):
    spec = {**F.PROJECT, "partner_email": F.Field(F.email, required=True), "budget": F.Field(F.money)}
    errors, cleaned, seen = [], [], {}
    for row, raw in rows:
        try:
            values = F.clean(spec, raw)
        except F.Invalid as error:
            errors += _field_errors(row, error)
            continue
        if not _duplicate(seen, values["project_code"], row, "project_code", errors):
            cleaned.append((row, values))
    if not cleaned:
        return [], errors

    # Partner check: one list call, then the hierarchy check once per distinct partner (fail closed).
    by_email = {p["email"].lower(): uuid.UUID(p["id"]) for p in await identity.partners()}
    ok: dict[uuid.UUID, bool] = {}
    for pid in {by_email[v["partner_email"]] for _, v in cleaned if v["partner_email"] in by_email}:
        person = await identity.hierarchy(pid)
        ok[pid] = bool(person and person.get("is_active") and person.get("is_partner"))

    planned = []
    for row, values in cleaned:
        pid = by_email.get(values.pop("partner_email"))
        if pid is None or not ok.get(pid):
            errors.append(_error(row, "partner_email", "is not an active partner in Identity"))
            continue
        values["partner_user_id"] = pid
        budget = values.pop("budget")
        existing = await S.find_project(session, values["project_code"])
        if budget is not None and existing is not None:
            too_low = S.below_used(await S.get_budget(session, existing.id), budget)
            if too_low:
                errors.append(_error(row, "budget", too_low.message))
                continue
        planned.append((row, partial(S.upsert_project, session, actor, values, budget)))
    return planned, errors


async def _check_tasks(session, identity, actor, rows):
    errors, planned, seen, projects = [], [], {}, {}
    for row, raw in rows:
        try:
            values = F.clean({"project_code": F.Field(F.code, required=True), **F.TASK}, raw)
        except F.Invalid as error:
            errors += _field_errors(row, error)
            continue
        code = values.pop("project_code")
        if _duplicate(seen, (code, values["task_code"]), row, "task_code", errors):
            continue
        if code not in projects:
            projects[code] = await S.find_project(session, code)
        if projects[code] is None:
            errors.append(_error(row, "project_code", f"project {code} does not exist"))
            continue
        planned.append((row, partial(S.upsert_task, session, actor, projects[code], values)))
    return planned, errors


async def _check_items(session, identity, actor, rows):
    errors, planned, seen = [], [], {}
    for row, raw in rows:
        raw = {**raw, "item_type": raw.get("type")}      # CSV column "type" = item_type
        try:
            values = F.clean(F.ITEM, raw)
        except F.Invalid as error:
            errors += _field_errors(row, error, {"item_type": "type"})
            continue
        if not _duplicate(seen, values["item_code"], row, "item_code", errors):
            planned.append((row, _first(partial(S.upsert_item, session, actor, values))))
    return planned, errors


async def _check_vendors(session, identity, actor, rows):
    """Which vendor does a row mean?
    - vendor_code given          -> that vendor (created with this code if new)
    - no code, GSTIN given       -> the vendor with that GSTIN, or a new vendor
    - no code, no GSTIN (A9)     -> by normalised name: an existing name is an error, a new name creates"""
    errors, planned = [], []
    seen_code, seen_gstin, seen_name = {}, {}, {}
    for row, raw in rows:
        try:
            values = F.clean(F.VENDOR, raw)
        except F.Invalid as error:
            errors += _field_errors(row, error)
            continue
        code, gstin = values["vendor_code"], values["gstin"]
        if code and _duplicate(seen_code, code, row, "vendor_code", errors):
            continue
        if gstin and _duplicate(seen_gstin, gstin, row, "gstin", errors):
            continue

        if code:
            vendor = await S.find_vendor(session, code)
            other = await S.vendor_by_gstin(session, gstin) if gstin else None
            if other is not None and (vendor is None or other.id != vendor.id):
                errors.append(_error(row, "gstin", f"is already used by vendor {other.vendor_code}"))
                continue
        elif gstin:
            vendor = await S.vendor_by_gstin(session, gstin)
        else:
            if _duplicate(seen_name, F.normal_name(values["name"]), row, "name", errors):
                continue
            same_name = await S.vendor_by_name(session, values["name"])
            if same_name is not None:
                errors.append(_error(row, "vendor_code",
                                     f"vendor exists ({same_name.vendor_code}), give its vendor_code"))
                continue
            vendor = None
        planned.append((row, _first(partial(S.upsert_vendor, session, actor, values, vendor))))
    return planned, errors


async def _check_vendor_items(session, identity, actor, rows):
    errors, planned, seen, vendors, items = [], [], {}, {}, {}
    for row, raw in rows:
        try:
            values = F.clean({"vendor_code": F.Field(F.code, required=True),
                              "item_code": F.Field(F.code, required=True), **F.VENDOR_ITEM}, raw)
        except F.Invalid as error:
            errors += _field_errors(row, error)
            continue
        vcode, icode = values.pop("vendor_code"), values.pop("item_code")
        if _duplicate(seen, (vcode, icode), row, "item_code", errors):
            continue
        if vcode not in vendors:
            vendors[vcode] = await S.find_vendor(session, vcode)
        if icode not in items:
            items[icode] = await S.find_item(session, icode)
        if vendors[vcode] is None:
            errors.append(_error(row, "vendor_code", f"vendor {vcode} does not exist"))
        if items[icode] is None:
            errors.append(_error(row, "item_code", f"item {icode} does not exist"))
        if vendors[vcode] is None or items[icode] is None:
            continue
        planned.append((row, _first(partial(S.upsert_vendor_item, session, actor, vendors[vcode], items[icode],
                                            values))))
    return planned, errors


def _first(write):
    """upsert_item / upsert_vendor / upsert_vendor_item return (row object, action); keep only the action."""
    async def run():
        return (await write())[1]
    return run


CHECKERS = {"projects": _check_projects, "tasks": _check_tasks, "items": _check_items,
            "vendors": _check_vendors, "vendor_items": _check_vendor_items}


async def import_csv(session: AsyncSession, identity: IdentityClient, actor: uuid.UUID, entity: str,
                     file_name: str | None, data: bytes) -> dict:
    """Does not commit; the route commits once. Raises CsvInvalid (nothing written) or IdentityUnavailable."""
    rows = read_rows(entity, data)
    planned, errors = await CHECKERS[entity](session, identity, actor, rows)
    if errors:
        log.info("csv_import_rejected", extra={"entity": entity, "rows": len(rows), "errors": len(errors)})
        raise CsvInvalid(errors)

    counts = {"created": 0, "updated": 0, "unchanged": 0}
    # Savepoint: if a row still fails while writing (for example spent changed meanwhile), every row of
    # this file is undone, not only the failing one.
    async with session.begin_nested():
        for row, write in planned:
            try:
                counts[await write()] += 1
            except S.MasterDataError as error:
                raise CsvInvalid([_error(row, error.field or "", error.message)]) from None
        name = safe_file_name(file_name)
        publish(session, "p2p.master_data_imported", entity=entity, file_name=name,
                sha256=hashlib.sha256(data).hexdigest(), rows=len(rows), changed_by=str(actor), **counts)
    # "created" is a built-in LogRecord field, so the counts get their own names in the log line
    log.info("csv_import_finished", extra={"entity": entity, "rows": len(rows), "rows_created": counts["created"],
                                           "rows_updated": counts["updated"], "rows_unchanged": counts["unchanged"]})
    return {"entity": entity, "rows": len(rows), **counts}

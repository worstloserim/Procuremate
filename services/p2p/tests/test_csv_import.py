"""CSV import (app/masterdata/csv_import.py): all or nothing, every error listed, safe to repeat."""
import uuid

import pytest
from sqlalchemy import func, select, text

from app.masterdata import service as S
from app.masterdata.csv_import import CsvInvalid, import_csv, read_rows, safe_file_name, template
from app.models import OutboxEvent, Project, Vendor
from app.settings import get_settings

ACTOR = uuid.uuid4()


def tag() -> str:
    return uuid.uuid4().hex[:6].upper()


def csv_bytes(*lines: str, bom: bool = False) -> bytes:
    data = ("\r\n".join(lines) + "\r\n").encode("utf-8")
    return b"\xef\xbb\xbf" + data if bom else data


async def count(session, model) -> int:
    return await session.scalar(select(func.count()).select_from(model))


async def outbox_count(session) -> int:
    return await count(session, OutboxEvent)


# ---------------------------------------------------------------- projects
@pytest.mark.asyncio
async def test_projects_file_creates_then_repeat_is_unchanged(session, identity):
    t = tag()
    identity.add(f"priya{t}@company.com")
    data = csv_bytes("project_code,name,partner_email,status,budget",
                     f"A{t},Alpha,PRIYA{t}@company.com,active,100000",
                     f"B{t},Beta,priya{t}@company.com,,")
    first = await import_csv(session, identity, ACTOR, "projects", "C:\\Users\\me\\projects.csv", data)
    assert (first["created"], first["updated"], first["unchanged"]) == (2, 0, 0)
    beta = await S.find_project(session, f"B{t}")
    assert beta.status == "active" and S.budget_view(await S.get_budget(session, beta.id))["amount"] == "0.00"

    summary = (await session.scalars(select(OutboxEvent).where(OutboxEvent.event_type == "p2p.master_data_imported")
                                     .order_by(OutboxEvent.id.desc()).limit(1))).one().payload
    assert summary["file_name"] == "projects.csv" and summary["changed_by"] == str(ACTOR)
    assert summary["created"] == 2 and len(summary["sha256"]) == 64

    events_before = await outbox_count(session)
    again = await import_csv(session, identity, ACTOR, "projects", "projects.csv", data)
    assert (again["created"], again["updated"], again["unchanged"]) == (0, 0, 2)   # rule 12: safe retry
    assert await outbox_count(session) == events_before + 1                        # only the import summary


@pytest.mark.asyncio
async def test_one_bad_row_saves_nothing_and_lists_every_error(session, identity):
    t = tag()
    identity.add(f"p{t}@company.com")
    identity.add(f"emp{t}@company.com", partner=False)
    before = (await count(session, Project), await outbox_count(session))
    data = csv_bytes("project_code,name,partner_email,status,budget",
                     f"G{t},Good,p{t}@company.com,active,500",
                     f"bad code {t},,emp{t}@company.com,open,-5",
                     f"U{t},Unknown owner,nobody{t}@company.com,active,1",
                     f"G{t},Duplicate,p{t}@company.com,active,1")
    with pytest.raises(CsvInvalid) as error:
        await import_csv(session, identity, ACTOR, "projects", "p.csv", data)
    found = {(e["row"], e["column"]) for e in error.value.errors}
    assert {(3, "project_code"), (3, "name"), (3, "status"), (3, "budget"),
            (4, "partner_email"), (5, "project_code")} <= found
    assert (await count(session, Project), await outbox_count(session)) == before


@pytest.mark.asyncio
async def test_non_partner_email_is_rejected(session, identity):
    t = tag()
    identity.add(f"emp{t}@company.com", partner=False)
    data = csv_bytes("project_code,name,partner_email,status,budget", f"N{t},X,emp{t}@company.com,active,1")
    with pytest.raises(CsvInvalid) as error:
        await import_csv(session, identity, ACTOR, "projects", "p.csv", data)
    assert error.value.errors == [{"row": 2, "column": "partner_email",
                                   "message": "is not an active partner in Identity"}]


@pytest.mark.asyncio
async def test_budget_below_used_in_a_file_is_an_error(session, identity):
    t = tag()
    identity.add(f"p{t}@company.com")
    head = "project_code,name,partner_email,status,budget"
    await import_csv(session, identity, ACTOR, "projects", "p.csv", csv_bytes(head, f"Q{t},Q,p{t}@company.com,,1000"))
    project = await S.find_project(session, f"Q{t}")
    await session.execute(text("UPDATE budgets SET spent = 600, committed = 300 WHERE project_id = :p"),
                          {"p": project.id})
    with pytest.raises(CsvInvalid) as error:
        await import_csv(session, identity, ACTOR, "projects", "p.csv", csv_bytes(head, f"Q{t},Q,p{t}@company.com,,899"))
    assert error.value.errors[0]["column"] == "budget" and "900.00" in error.value.errors[0]["message"]


# ---------------------------------------------------------------- file checks
def test_bom_is_accepted():
    rows = read_rows("tasks", csv_bytes("project_code,task_code,name,status", "P1,T1,Design,", bom=True))
    assert rows == [(2, {"project_code": "P1", "task_code": "T1", "name": "Design", "status": ""})]


def test_header_problems_are_listed():
    with pytest.raises(CsvInvalid) as error:
        read_rows("tasks", csv_bytes("project_code,name,colour", "P1,Design,red"))
    assert {(e["column"], e["message"]) for e in error.value.errors} == {
        ("task_code", "column is missing"), ("status", "column is missing"), ("colour", "unknown column")}


def test_too_many_rows_and_too_many_bytes(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "csv_max_rows", 2)
    with pytest.raises(CsvInvalid) as error:
        read_rows("tasks", csv_bytes("project_code,task_code,name,status", "P,T1,a,", "P,T2,b,", "P,T3,c,"))
    assert "more than 2 rows" in error.value.errors[0]["message"]
    monkeypatch.setattr(settings, "csv_max_bytes", 10)
    with pytest.raises(CsvInvalid) as error:
        read_rows("tasks", csv_bytes("project_code,task_code,name,status"))
    assert "larger than 10 bytes" in error.value.errors[0]["message"]


@pytest.mark.parametrize("data, message", [
    (b"", "empty"),
    (csv_bytes("project_code,task_code,name,status"), "no data rows"),
    ("project_code,task_code,name,status\r\nP,T,Caf\xe9,\r\n".encode("latin-1"), "UTF-8"),
])
def test_empty_no_rows_and_wrong_encoding(data, message):
    with pytest.raises(CsvInvalid) as error:
        read_rows("tasks", data)
    assert message in error.value.errors[0]["message"]


def test_wrong_value_count_and_blank_lines():
    with pytest.raises(CsvInvalid) as error:
        read_rows("tasks", csv_bytes("project_code,task_code,name,status", "", "P,T1,a", "P,T2,b,"))
    assert error.value.errors == [{"row": 3, "column": "", "message": "has 3 values, the header has 4"}]


def test_template_and_file_name():
    assert template("vendor_items") == "vendor_code,item_code,latest_price,lead_time_days,warranty,status\r\n"
    assert safe_file_name("C:\\a\\b\\..\\vendors.csv") == "vendors.csv"
    assert safe_file_name(None) == "upload.csv" and len(safe_file_name("x" * 500)) == 200


# ---------------------------------------------------------------- tasks, items, mappings
@pytest.mark.asyncio
async def test_tasks_items_and_mappings(session, identity):
    t = tag()
    identity.add(f"p{t}@company.com")
    await import_csv(session, identity, ACTOR, "projects", "p.csv", csv_bytes(
        "project_code,name,partner_email,status,budget", f"P{t},P,p{t}@company.com,,"))
    tasks = await import_csv(session, identity, ACTOR, "tasks", "t.csv", csv_bytes(
        "project_code,task_code,name,status", f"P{t},T01,Design,", f"P{t},T02,Build,closed"))
    assert tasks["created"] == 2
    with pytest.raises(CsvInvalid) as error:
        await import_csv(session, identity, ACTOR, "tasks", "t.csv", csv_bytes(
            "project_code,task_code,name,status", f"NOPE{t},T01,Design,"))
    assert error.value.errors[0]["message"] == f"project NOPE{t} does not exist"

    item_head = "item_code,name,description,unit,category,type,status"
    with pytest.raises(CsvInvalid) as error:
        await import_csv(session, identity, ACTOR, "items", "i.csv", csv_bytes(
            item_head, f"I{t},Laptop,,,IT,goods,", f"R{t},AC repair,,visit,Facilities,toaster,"))
    assert error.value.errors[0]["row"] == 3 and error.value.errors[0]["column"] == "type"
    assert await S.find_item(session, f"I{t}") is None              # the good row was not saved either
    items = await import_csv(session, identity, ACTOR, "items", "i.csv", csv_bytes(
        item_head, f"I{t},Laptop,,,IT,goods,", f"R{t},AC repair,,visit,Facilities,repair_service,"))
    assert items["created"] == 2

    vendors = await import_csv(session, identity, ACTOR, "vendors", "v.csv", csv_bytes(
        VENDOR_HEAD, f"VC{t},Acme {t},,,,,,,,30,"))
    assert vendors["created"] == 1
    mapping_head = "vendor_code,item_code,latest_price,lead_time_days,warranty,status"
    mappings = await import_csv(session, identity, ACTOR, "vendor_items", "m.csv", csv_bytes(
        mapping_head, f"vc{t},i{t},80000,7,,", f"VC{t},R{t},2500,2,90 days,"))
    assert mappings["created"] == 2
    with pytest.raises(CsvInvalid) as error:
        await import_csv(session, identity, ACTOR, "vendor_items", "m.csv", csv_bytes(
            mapping_head, f"VC{t},NOPE{t},1,,,", f"VC{t},I{t},1,,,", f"VC{t},I{t},2,,,"))
    assert {(e["row"], e["column"]) for e in error.value.errors} == {(2, "item_code"), (4, "item_code")}


# ---------------------------------------------------------------- vendors (A9 and GSTIN)
VENDOR_HEAD = ("vendor_code,name,contact_person,quote_email,accounts_email,phone,gstin,pan,address,"
               "payment_terms_days,status")


@pytest.mark.asyncio
async def test_blank_code_and_no_gstin_same_file_twice_is_an_error_the_second_time(session, identity):
    t = tag()
    data = csv_bytes(VENDOR_HEAD, f",Acme Traders {t},Ravi,sales@acme.example,,,,,,30,")
    first = await import_csv(session, identity, ACTOR, "vendors", "v.csv", data)
    assert first["created"] == 1
    new_code = (await S.vendor_by_name(session, f"Acme Traders {t}")).vendor_code
    assert new_code.startswith("V")

    before = (await count(session, Vendor), await outbox_count(session))
    with pytest.raises(CsvInvalid) as error:
        await import_csv(session, identity, ACTOR, "vendors", "v.csv", data)
    assert error.value.errors == [{"row": 2, "column": "vendor_code",
                                   "message": f"vendor exists ({new_code}), give its vendor_code"}]
    assert (await count(session, Vendor), await outbox_count(session)) == before   # nothing saved


@pytest.mark.asyncio
async def test_name_match_ignores_case_and_extra_spaces(session, identity):
    t = tag()
    await import_csv(session, identity, ACTOR, "vendors", "v.csv", csv_bytes(VENDOR_HEAD, f",Acme Traders {t},,,,,,,,,"))
    with pytest.raises(CsvInvalid) as error:
        await import_csv(session, identity, ACTOR, "vendors", "v.csv",
                         csv_bytes(VENDOR_HEAD, f',"  acme   TRADERS {t.lower()} ",,,,,,,,,'))
    assert "vendor exists" in error.value.errors[0]["message"]


@pytest.mark.asyncio
async def test_same_new_name_twice_in_one_file_is_an_error(session, identity):
    t = tag()
    with pytest.raises(CsvInvalid) as error:
        await import_csv(session, identity, ACTOR, "vendors", "v.csv", csv_bytes(
            VENDOR_HEAD, f",Fresh {t},,,,,,,,,", f",fresh  {t},,,,,,,,,"))
    assert error.value.errors == [{"row": 3, "column": "name", "message": "also appears in row 2"}]
    assert await S.vendor_by_name(session, f"Fresh {t}") is None


@pytest.mark.asyncio
async def test_blank_code_with_gstin_updates_that_vendor(session, identity):
    t = tag()
    gstin = f"27{t[:5].translate(str.maketrans('0123456789', 'GHIJKLMNOP'))}1234F1Z5"
    await import_csv(session, identity, ACTOR, "vendors", "v.csv", csv_bytes(VENDOR_HEAD, f",Gst Co {t},,,,,{gstin},,,15,"))
    again = await import_csv(session, identity, ACTOR, "vendors", "v.csv",
                             csv_bytes(VENDOR_HEAD, f",Gst Co {t},,,,,{gstin},,,45,"))
    assert (again["created"], again["updated"]) == (0, 1)
    assert (await S.vendor_by_gstin(session, gstin)).payment_terms_days == 45
    # a different code with the same GSTIN is refused
    with pytest.raises(CsvInvalid) as error:
        await import_csv(session, identity, ACTOR, "vendors", "v.csv",
                         csv_bytes(VENDOR_HEAD, f"OTHER{t},Other,,,,,{gstin},,,,"))
    assert error.value.errors[0]["column"] == "gstin" and "already used" in error.value.errors[0]["message"]

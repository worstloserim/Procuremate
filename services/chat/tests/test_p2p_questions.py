"""'What is the status of my request?' and 'Which projects are running under me?' (Batch P1.5, P2P_DESIGN
section 8). Answers come from P2P's /my/tickets and /my/projects with the employee's own token."""
import pytest

from app.pipeline import p2p_agent

from tests.test_pipeline import person
from tests.test_purchase_flow import Chat, FakeP2P, ScriptLLM, make

TICKETS = [
    {"ticket_number": "RT0000002", "status": "awaiting_vendor_details", "item_name": "Standing desk",
     "quantity": "1", "unit": "each", "customer_notes": []},
    {"ticket_number": "RT0000001", "status": "awaiting_partner_approval", "item_name": "Laptop Dell 5440",
     "quantity": "2", "unit": "each",
     "customer_notes": [{"body": "Your request RT0000001 is raised.", "created_at": "2026-11-24T10:00:00Z"},
                        {"body": "Your partner has not approved yet.", "created_at": "2026-11-25T10:00:00Z"}]},
]


class QuestionsP2P(FakeP2P):
    def __init__(self, tickets=None, projects=None, down=False):
        super().__init__(down=down)
        self.tickets = TICKETS if tickets is None else tickets
        self.projects = projects or []

    async def my_tickets(self, token):
        self._call("my_tickets")
        return self.tickets

    async def my_projects(self, token):
        self._call("my_projects")
        return self.projects


async def ask(question, intent, p2p, who=None):
    llm = ScriptLLM({}, {question: intent})
    return await Chat(make(llm, p2p), who).say(question)


@pytest.mark.asyncio
async def test_status_lists_own_requests_with_the_latest_customer_note():
    result = await ask("What is the status of my request?", "ticket_status", QuestionsP2P())
    answer = result["answer"]
    assert result["status"] == "ANSWERED" and result["citations"] == []
    assert "RT0000001: 2 each Laptop Dell 5440, waiting for partner approval." in answer
    assert "Latest update: Your partner has not approved yet." in answer
    assert "waiting for vendor details" in answer
    assert result.get("p2p_next") is None


@pytest.mark.asyncio
async def test_status_of_a_named_ticket_shows_only_that_ticket():
    result = await ask("where is rt0000002?", "ticket_status", QuestionsP2P())
    assert "RT0000002" in result["answer"] and "RT0000001" not in result["answer"]


@pytest.mark.asyncio
async def test_a_ticket_that_is_not_mine_is_not_found():
    result = await ask("status of RT0000009", "ticket_status", QuestionsP2P())
    assert "could not find RT0000009" in result["answer"]


@pytest.mark.asyncio
async def test_no_tickets_yet():
    result = await ask("any update on my purchase?", "ticket_status", QuestionsP2P(tickets=[]))
    assert result["answer"].startswith("You have no purchase requests yet")


@pytest.mark.asyncio
async def test_status_when_p2p_is_down():
    result = await ask("status of my request", "ticket_status", QuestionsP2P(down=True))
    assert result["status"] == "SERVICE_ERROR" and result["answer"] == p2p_agent.UNAVAILABLE


@pytest.mark.asyncio
async def test_partner_sees_own_projects_with_task_codes():
    projects = [{"project_code": "PRJ-101", "name": "Office fit-out", "status": "active",
                 "tasks": [{"task_code": "T01", "name": "Furniture", "status": "active"},
                           {"task_code": "T02", "name": "IT", "status": "closed"}]}]
    p2p = QuestionsP2P(projects=projects)
    result = await ask("Which projects are running under me?", "my_projects", p2p, person("employee", "partner"))
    assert "You own 1 project:" in result["answer"]
    assert "PRJ-101 Office fit-out (active). Tasks: T01, T02 (closed)" in result["answer"]


@pytest.mark.asyncio
async def test_non_partner_is_told_without_calling_p2p():
    p2p = QuestionsP2P()
    result = await ask("Which projects are running under me?", "my_projects", p2p, person("employee"))
    assert "for partners" in result["answer"] and p2p.calls == []

import json

from fastapi.testclient import TestClient

from app.api.chat import _pieces, _sse
from app.main import app


def test_answer_is_split_into_words_without_losing_text():
    answer = "The hotel limit in Mumbai is Rs 9,000 per night [S1].\nClaim within 30 days [S2]."
    pieces = _pieces(answer)
    assert "".join(pieces) == answer               # nothing lost, spaces and line breaks kept
    assert pieces[0] == "The " and "9,000 " in pieces


def test_sse_format():
    line = _sse({"type": "delta", "text": "Mumbai "})
    assert line.startswith("data: ") and line.endswith("\n\n")
    assert json.loads(line[6:]) == {"type": "delta", "text": "Mumbai "}


def test_stream_needs_a_token():
    assert TestClient(app).post("/v1/chat/stream", json={"message": "hi"}).status_code == 401

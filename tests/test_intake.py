from types import SimpleNamespace

import pytest

from app import db, llm
from app.examples import EXAMPLES

VALID = {"name": "Sam Sample", "company": "Example Co", "message": "Do you support Linux laptops?"}


def tickets():
    with db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tickets")]


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", ""),
        ("name", "   "),
        ("name", "x" * 81),
        ("company", ""),
        ("company", "x" * 121),
        ("message", "short"),
        ("message", "x" * 4001),
    ],
)
def test_invalid_input_is_rejected_and_not_saved(client, field, value):
    response = client.post("/tickets", data=VALID | {field: value})
    assert response.status_code == 422
    assert tickets() == []


def test_crlf_counts_as_one_character(client):
    client.post("/tickets", data=VALID | {"message": "x" * 3998 + "\r\ny"})
    assert len(tickets()[0]["message"]) == 4000


@pytest.mark.parametrize("key", EXAMPLES)
def test_every_example_is_classified_in_demo_mode(client, key):
    example = {k: EXAMPLES[key][k] for k in ("name", "company", "message")}
    page = client.post("/tickets", data=example)
    assert tickets()[0]["status"] in {"draft_ready", "blocked", "spam"}
    assert "DEMO MODE" in page.text
    assert tickets()[0]["ai_source"] in page.text


def test_unknown_text_in_demo_mode_goes_to_a_human(client):
    client.post("/tickets", data=VALID)
    ticket = tickets()[0]
    assert (ticket["status"], ticket["category"]) == ("needs_manual", None)


def test_user_content_is_escaped(client):
    page = client.post("/tickets", data=VALID | {"name": "<script>alert(1)</script>"})
    assert "<script>" not in page.text
    assert "&lt;script&gt;" in page.text


def test_foreign_host_header_is_rejected(client):
    assert client.get("/panel", headers={"host": "attacker.example.com"}).status_code == 400


def fake_gemini(monkeypatch, status="completed", output=None, error=None):
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        if error:
            raise error
        return SimpleNamespace(status=status, output_text=output)

    monkeypatch.setenv("GEMINI_API_KEY", "test-value")
    monkeypatch.setattr(
        llm.genai,
        "Client",
        lambda **_: SimpleNamespace(interactions=SimpleNamespace(create=create)),
    )
    return calls


def test_live_call_keeps_customer_text_out_of_instructions(client, monkeypatch):
    answer = '{"category": "question", "urgency": "low", "purchase_intent": false}'
    calls = fake_gemini(monkeypatch, output=answer)
    client.post("/tickets", data=VALID)
    assert tickets()[0]["category"] == "question"
    assert calls[0]["store"] is False
    assert "tools" not in calls[0]
    assert VALID["message"] in calls[0]["input"]
    assert VALID["message"] not in calls[0]["system_instruction"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"error": TimeoutError()},
        {"status": "failed"},
        {"output": "not json"},
        {"output": '{"category": "approved", "urgency": "low", "purchase_intent": false}'},
    ],
)
def test_model_failure_keeps_the_ticket_for_a_human(client, monkeypatch, kwargs):
    fake_gemini(monkeypatch, **kwargs)
    assert client.post("/tickets", data=VALID).status_code == 200
    assert tickets()[0]["status"] == "needs_manual"

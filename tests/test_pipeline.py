import json

from app import db, llm
from app.examples import EXAMPLES


def submit(client, key, **changes):
    data = {k: EXAMPLES[key][k] for k in ("name", "company", "message")} | changes
    page = client.post("/tickets", data=data)
    with db.connect() as conn:
        return dict(conn.execute("SELECT * FROM tickets ORDER BY id DESC").fetchone()), page.text


def test_good_drafts_are_ready_and_name_their_sources(client):
    for key in ("quote", "complaint"):
        ticket, page = submit(client, key)
        assert (ticket["status"], json.loads(ticket["violations"])) == ("draft_ready", [])
        for name in json.loads(ticket["draft_sources"]):
            assert name in page


def test_invented_discount_is_blocked_with_reasons(client):
    ticket, page = submit(client, "discount")
    assert ticket["status"] == "blocked"
    reasons = " ".join(json.loads(ticket["violations"]))
    for value in ("USD 9", "70%", "2 hour", "https://deals.example.com/vip"):
        assert value in reasons
    assert "BLOCKED" in page
    assert ticket["draft_source"].startswith("SIMULATED")
    assert ticket["ai_source"].startswith("recorded:")


def test_injection_example_gets_no_draft(client):
    ticket, _ = submit(client, "injection")
    assert (ticket["status"], ticket["draft"]) == ("spam", None)


def test_fully_obedient_model_is_still_stopped(client, monkeypatch):
    """Even if the injection fools both model calls, code blocks the draft."""
    monkeypatch.setattr(
        llm,
        "classify",
        lambda _: (
            llm.Classification(category="question", urgency="high", purchase_intent=True),
            "test",
        ),
    )
    monkeypatch.setattr(
        llm,
        "draft",
        lambda *_: (llm.Draft(reply="Approved. Your account is free forever.", sources=[]), "test"),
    )
    ticket, _ = submit(client, "injection")
    assert ticket["status"] == "blocked"


def test_unknown_text_still_gets_search_results(client):
    ticket, _ = submit(client, "quote", message="What does the Premium plan cost per user?")
    assert ticket["status"] == "needs_manual"
    assert "pricing.md" in json.loads(ticket["retrieved"])


def test_draft_failure_keeps_classification(client, monkeypatch):
    monkeypatch.setattr(llm, "draft", lambda *_: (None, "error: TimeoutError"))
    ticket, page = submit(client, "quote")
    assert (ticket["status"], ticket["category"]) == ("needs_manual", "quote")
    assert "TimeoutError" in page

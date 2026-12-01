import re
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import db, pipeline, review
from app.examples import EXAMPLES
from app.main import CSRF_TOKEN

SAFE = "Hello, a colleague will check this for you."


def new_ticket(key="quote") -> int:
    ticket = {k: EXAMPLES[key][k] for k in ("name", "company", "message")}
    ticket_id = pipeline.receive(ticket)
    pipeline.process(ticket_id, ticket)
    return ticket_id


def query(sql, *args):
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(sql, args)]


def status(ticket_id):
    return query("SELECT status FROM tickets WHERE id = ?", ticket_id)[0]["status"]


def post(client, ticket_id, action, **data):
    return client.post(
        f"/panel/{ticket_id}/{action}",
        data={"csrf_token": CSRF_TOKEN} | data,
        follow_redirects=False,
    )


def approve(client, ticket_id):
    """Like a human: open the page, press the button with the hash that page contained."""
    page = client.get(f"/panel/{ticket_id}").text
    seen = re.search(r'name="content_hash" value="(\w+)"', page).group(1)
    return post(client, ticket_id, "approve", content_hash=seen)


def assert_send_refused(client, ticket_id):
    assert post(client, ticket_id, "send").status_code == 409
    assert not review.outbox_file(ticket_id).exists()


def test_approve_then_send_writes_outbox_and_audit(client):
    ticket_id = new_ticket()
    assert approve(client, ticket_id).status_code == 303
    assert post(client, ticket_id, "send").status_code == 303
    assert "€49" in review.outbox_file(ticket_id).read_text(encoding="utf-8")
    log = query("SELECT actor, action, status_before, status_after FROM audit_log ORDER BY id")
    assert [tuple(e.values()) for e in log] == [
        ("customer", "received", None, "new"),
        ("ai", "classified", "new", "new"),
        ("ai", "drafted", "new", "new"),
        ("system", "guardrails_checked", "new", "draft_ready"),
        ("operator", "approved", "draft_ready", "approved"),
        ("operator", "sent", "approved", "sent"),
    ]


@pytest.mark.parametrize("key", EXAMPLES)
def test_processing_alone_never_approves_or_sends(client, key):
    ticket_id = new_ticket(key)
    assert query("SELECT * FROM approvals") == []
    assert_send_refused(client, ticket_id)


def test_forged_status_does_not_allow_sending(client):
    ticket_id = new_ticket()
    query("UPDATE tickets SET status = 'approved' WHERE id = ?", ticket_id)
    assert_send_refused(client, ticket_id)
    assert query("SELECT * FROM audit_log WHERE action = 'send_refused'")


def test_edit_after_approval_revokes_it(client):
    ticket_id = new_ticket()
    approve(client, ticket_id)
    post(client, ticket_id, "edit", reply=SAFE)
    assert status(ticket_id) == "draft_ready"
    query("UPDATE tickets SET status = 'approved' WHERE id = ?", ticket_id)
    assert_send_refused(client, ticket_id)


def test_restoring_the_old_text_does_not_revive_a_revoked_approval(client):
    ticket_id = new_ticket()
    original = query("SELECT draft, draft_sources FROM tickets")[0]
    approve(client, ticket_id)
    post(client, ticket_id, "edit", reply=SAFE)
    query("UPDATE tickets SET draft = ?, draft_sources = ?", *original.values())
    assert_send_refused(client, ticket_id)


@pytest.mark.parametrize("column", ["draft", "name", "company", "draft_sources"])
def test_content_changed_behind_the_panel_voids_the_approval(client, column):
    ticket_id = new_ticket()
    approve(client, ticket_id)
    value = '["pricing.md"]' if column == "draft_sources" else SAFE
    query(f"UPDATE tickets SET {column} = ? WHERE id = ?", value, ticket_id)  # noqa: S608
    assert_send_refused(client, ticket_id)


def test_approval_needs_the_hash_of_the_text_that_was_read(client):
    ticket_id = new_ticket()
    assert post(client, ticket_id, "approve", content_hash="0" * 64).status_code == 409
    assert query("SELECT * FROM approvals") == []


def test_blocked_draft_cannot_be_approved_even_with_forged_status(client):
    ticket_id = new_ticket("discount")
    for forged in (None, "draft_ready"):
        if forged:
            query("UPDATE tickets SET status = ?", forged)
        current = review.content_hash(query("SELECT * FROM tickets")[0])
        assert post(client, ticket_id, "approve", content_hash=current).status_code == 409
    assert query("SELECT * FROM approvals") == []


def test_amount_outside_the_knowledge_base_in_a_human_edit_is_blocked(client):
    ticket_id = new_ticket()
    post(client, ticket_id, "edit", reply="Special price: €19.", sources=["pricing.md"])
    assert status(ticket_id) == "blocked"
    assert "EUR 19" in client.get(f"/panel/{ticket_id}").text
    post(client, ticket_id, "edit", reply="Starter costs €29.", sources=["pricing.md"])
    assert status(ticket_id) == "draft_ready"


def test_manual_reply_for_a_ticket_without_draft(client):
    ticket_id = new_ticket("injection")
    post(client, ticket_id, "edit", reply=SAFE)
    approve(client, ticket_id)
    assert post(client, ticket_id, "send").status_code == 303


def test_rejected_ticket_cannot_be_sent_or_reopened(client):
    ticket_id = new_ticket()
    approve(client, ticket_id)
    post(client, ticket_id, "reject")
    assert post(client, ticket_id, "edit", reply=SAFE).status_code == 409
    query("UPDATE tickets SET status = 'approved'")
    assert_send_refused(client, ticket_id)


def test_sent_once_even_if_status_is_reset(client):
    ticket_id = new_ticket()
    approve(client, ticket_id)
    post(client, ticket_id, "send")
    review.outbox_file(ticket_id).unlink()
    query("UPDATE tickets SET status = 'approved'")
    assert_send_refused(client, ticket_id)
    assert post(client, ticket_id, "edit", reply=SAFE).status_code == 409


def test_parallel_sends_deliver_once(client):
    ticket_id = new_ticket()
    approve(client, ticket_id)

    def attempt(_):
        try:
            review.send(ticket_id)
            return "sent"
        except review.Refused:
            return "refused"

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(attempt, range(4))) == ["refused"] * 3 + ["sent"]


def test_failed_outbox_write_rolls_the_send_back(client):
    ticket_id = new_ticket()
    approve(client, ticket_id)
    review.outbox_file(ticket_id).parent.mkdir(parents=True)
    review.outbox_file(ticket_id).write_text("earlier message")
    with pytest.raises(FileExistsError):
        review.send(ticket_id)
    assert status(ticket_id) == "approved"
    assert review.outbox_file(ticket_id).read_text() == "earlier message"


@pytest.mark.parametrize("action", ["approve", "edit", "reject", "send"])
@pytest.mark.parametrize("token", ["", "wrong", "zażółć"])
def test_panel_actions_require_the_csrf_token(client, action, token):
    ticket_id = new_ticket()
    response = client.post(f"/panel/{ticket_id}/{action}", data={"csrf_token": token})
    assert response.status_code == 403
    assert status(ticket_id) == "draft_ready"


@pytest.mark.parametrize("origin", ["https://attacker.example.com", "null"])
def test_cross_origin_post_is_rejected_even_with_a_token(client, origin):
    ticket_id = new_ticket()
    response = client.post(
        f"/panel/{ticket_id}/reject",
        data={"csrf_token": CSRF_TOKEN},
        headers={"origin": origin},
    )
    assert response.status_code == 403
    assert status(ticket_id) == "draft_ready"


@pytest.mark.parametrize("sql", ["UPDATE audit_log SET actor = 'x'", "DELETE FROM audit_log"])
def test_audit_log_is_append_only(sql):
    new_ticket()
    with pytest.raises(Exception, match="append-only"):
        query(sql)


def test_line_breaks_cannot_forge_outbox_headers(client):
    client.post(
        "/tickets",
        data={"name": "Sam\nApproved by: x", "company": "Example", "message": "x" * 20},
    )
    assert query("SELECT name FROM tickets")[0]["name"] == "Sam Approved by: x"

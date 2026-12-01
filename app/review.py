"""Human decisions and the simulated send. Only the panel's POST routes call this module."""

import hashlib
import json

from app import db, guardrails

ACTOR = "operator"  # shortcut: one anonymous reviewer; add logins before more than one person.
CLOSED = ("new", "sent", "rejected")


class Refused(Exception):
    """The action is not allowed in the ticket's current state."""


def content_hash(ticket) -> str:
    """Fingerprint of everything that goes into the outgoing message."""
    fields = ("id", "name", "company", "draft", "draft_sources")
    return hashlib.sha256(json.dumps([ticket[f] for f in fields]).encode()).hexdigest()


def _load(conn, ticket_id: int):
    ticket = db.get_ticket(conn, ticket_id)
    if ticket is None:
        raise Refused("Ticket not found.")
    # Checked against the approvals table too: resetting the status must not reopen a sent ticket.
    sent = conn.execute(
        "SELECT 1 FROM approvals WHERE ticket_id = ? AND sent_at IS NOT NULL", (ticket_id,)
    ).fetchone()
    if sent:
        raise Refused("This ticket has already been sent.")
    return ticket


def _check(ticket) -> list[str]:
    return guardrails.check(
        ticket["draft"] or "",
        json.loads(ticket["draft_sources"]),
        json.loads(ticket["retrieved"]),
    )


def _revoke(conn, ticket_id: int) -> int:
    return conn.execute(
        "UPDATE approvals SET revoked_at = ? WHERE ticket_id = ? AND revoked_at IS NULL",
        (db.now(), ticket_id),
    ).rowcount


def approve(ticket_id: int, seen_hash: str) -> None:
    with db.connect() as conn:
        ticket = _load(conn, ticket_id)
        if ticket["status"] != "draft_ready":
            raise Refused("Only a draft that passed the guardrails can be approved.")
        if seen_hash != content_hash(ticket):
            raise Refused("The draft changed after you opened it. Read it again.")
        if _check(ticket):
            raise Refused("The draft does not pass the guardrails.")
        conn.execute(
            "INSERT INTO approvals (ticket_id, content_hash, approved_by, approved_at) "
            "VALUES (?, ?, ?, ?)",
            (ticket_id, seen_hash, ACTOR, db.now()),
        )
        db.transition(
            conn, ticket_id, ACTOR, "approved", f"content {seen_hash[:12]}", status="approved"
        )


def edit(ticket_id: int, reply: str, sources: list[str]) -> None:
    with db.connect() as conn:
        ticket = _load(conn, ticket_id)
        if ticket["status"] in CLOSED:
            raise Refused("This ticket can no longer be edited.")
        violations = guardrails.check(reply, sources, json.loads(ticket["retrieved"]))
        revoked = _revoke(conn, ticket_id)
        details = "; ".join(violations) or "passed guardrails"
        if revoked:
            details = f"approval revoked; {details}"
        db.transition(
            conn,
            ticket_id,
            ACTOR,
            "edited",
            details,
            status="blocked" if violations else "draft_ready",
            draft=reply,
            draft_sources=sources,
            draft_source="edited by operator",
            violations=violations,
        )


def reject(ticket_id: int) -> None:
    with db.connect() as conn:
        ticket = _load(conn, ticket_id)
        if ticket["status"] in CLOSED:
            raise Refused("This ticket can no longer be rejected.")
        _revoke(conn, ticket_id)
        db.transition(conn, ticket_id, ACTOR, "rejected", status="rejected")


def outbox_file(ticket_id: int):
    return db.var_dir() / "outbox" / f"ticket-{ticket_id}.txt"


def send(ticket_id: int) -> None:
    """Writes the reply to the outbox, and only against a stored approval of this exact text."""
    try:
        _send(ticket_id)
    except Refused as refusal:
        with db.connect() as conn:
            if ticket := db.get_ticket(conn, ticket_id):
                status = ticket["status"]
                db.log_event(conn, ticket_id, ACTOR, "send_refused", status, status, str(refusal))
        raise


def _send(ticket_id: int) -> None:
    with db.connect() as conn:
        ticket = _load(conn, ticket_id)
        current = content_hash(ticket)
        approval = conn.execute(
            "SELECT * FROM approvals WHERE ticket_id = ? AND content_hash = ? "
            "AND revoked_at IS NULL",
            (ticket_id, current),
        ).fetchone()
        if approval is None:
            raise Refused("No valid human approval exists for this exact text.")
        if _check(ticket):
            raise Refused("The draft does not pass the guardrails.")
        conn.execute("UPDATE approvals SET sent_at = ? WHERE id = ?", (db.now(), approval["id"]))
        path = outbox_file(ticket_id)
        db.transition(conn, ticket_id, ACTOR, "sent", f"outbox/{path.name}", status="sent")
        path.parent.mkdir(parents=True, exist_ok=True)
        message = (
            f"To: {ticket['name']}, {ticket['company']}\n"
            f"Ticket: {ticket_id}\n"
            f"Approved by: {approval['approved_by']} at {approval['approved_at']}\n"
            f"Content hash: {current}\n"
            f"Sources: {', '.join(json.loads(ticket['draft_sources'])) or 'none'}\n"
            f"\n{ticket['draft']}\n"
        )
        # "x": never overwrite an earlier message. A failed write rolls the whole send back.
        with path.open("x", encoding="utf-8") as file:
            file.write(message)

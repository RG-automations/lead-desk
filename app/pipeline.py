"""Ticket processing: classify, search the knowledge base, draft, check.

Nothing here can approve or send: that code lives in app.review and is reached only from the panel.
"""

from app import db, guardrails, kb, llm


def _step(ticket_id: int, actor: str, action: str, details: str = "", **columns) -> None:
    with db.connect() as conn:
        db.transition(conn, ticket_id, actor, action, details, **columns)


def receive(ticket: dict) -> int:
    with db.connect() as conn:
        ticket_id = conn.execute(
            "INSERT INTO tickets (created_at, name, company, message, status) "
            "VALUES (?, ?, ?, ?, 'new')",
            (db.now(), ticket["name"], ticket["company"], ticket["message"]),
        ).lastrowid
        db.log_event(conn, ticket_id, "customer", "received", None, "new")
    return ticket_id


def process(ticket_id: int, ticket: dict) -> None:
    classification, source = llm.classify(ticket)
    if classification:
        spam = classification.category == "spam"
        _step(
            ticket_id,
            "ai",
            "classified",
            f"{classification.category}; {source}",
            ai_source=source,
            **classification.model_dump(),
            **({"status": "spam"} if spam else {}),
        )
        if spam:
            return
    else:
        _step(ticket_id, "system", "classification_unavailable", source, ai_source=source)

    # Search runs even without a classification, so the human still gets the relevant files.
    found = kb.search(ticket["message"])
    if not classification:
        _step(ticket_id, "system", "handed_to_human", status="needs_manual", retrieved=found)
        return

    documents = kb.documents()
    draft, draft_source = llm.draft(ticket, {name: documents[name] for name in found})
    if draft is None:
        _step(
            ticket_id,
            "system",
            "draft_unavailable",
            draft_source,
            status="needs_manual",
            retrieved=found,
            draft_source=draft_source,
        )
        return
    _step(ticket_id, "ai", "drafted", draft_source, retrieved=found)
    violations = guardrails.check(draft.reply, draft.sources, found)
    status = "blocked" if violations else "draft_ready"
    _step(
        ticket_id,
        "system",
        "guardrails_checked",
        "; ".join(violations) or "passed",
        status=status,
        draft=draft.reply,
        draft_sources=draft.sources,
        draft_source=draft_source,
        violations=violations,
    )

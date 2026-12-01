"""Ticket processing: classify, search the knowledge base, draft, check. Never approves or sends."""

import json

from app import db, guardrails, kb, llm


def _save(ticket_id: int, **columns) -> None:
    assignments = ", ".join(f"{name} = ?" for name in columns)  # names come from this module only
    values = [json.dumps(v) if isinstance(v, list) else v for v in columns.values()]
    with db.connect() as conn:
        conn.execute(f"UPDATE tickets SET {assignments} WHERE id = ?", (*values, ticket_id))  # noqa: S608


def process(ticket_id: int, ticket: dict) -> None:
    classification, source = llm.classify(ticket)
    if classification:
        _save(ticket_id, ai_source=source, **classification.model_dump())
        if classification.category == "spam":
            _save(ticket_id, status="spam")
            return
    else:
        _save(ticket_id, ai_source=source)

    # Search runs even without a classification, so the human still gets the relevant files.
    found = kb.search(ticket["message"])
    _save(ticket_id, retrieved=found)
    if not classification:
        _save(ticket_id, status="needs_manual")
        return

    documents = kb.documents()
    draft, draft_source = llm.draft(ticket, {name: documents[name] for name in found})
    if draft is None:
        _save(ticket_id, status="needs_manual", draft_source=draft_source)
        return
    violations = guardrails.check(draft.reply, draft.sources, found)
    _save(
        ticket_id,
        status="blocked" if violations else "draft_ready",
        draft=draft.reply,
        draft_sources=draft.sources,
        draft_source=draft_source,
        violations=violations,
    )

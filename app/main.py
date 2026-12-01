import json
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import db, llm, pipeline, review
from app.examples import EXAMPLES

LIMITS = {"name": (1, 80), "company": (1, 120), "message": (10, 4000)}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
# Rejects foreign Host headers, which blocks DNS-rebinding attacks on a loopback service.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
# One random token per process. Another website cannot read our pages, so it cannot learn it.
CSRF_TOKEN = secrets.token_urlsafe(32)
templates.env.globals.update(
    demo_mode=lambda: not llm.api_key(), model=llm.MODEL, csrf_token=CSRF_TOKEN
)


def require_csrf(csrf_token: str = Form("")) -> None:
    if not secrets.compare_digest(csrf_token.encode(), CSRF_TOKEN.encode()):
        raise HTTPException(403, "Invalid or expired form token. Reload the page and try again.")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    origin = request.headers.get("origin")
    foreign = origin is not None and urlsplit(origin).netloc != request.headers.get("host")
    if request.method == "POST" and foreign:
        response = PlainTextResponse("Cross-site request rejected.", status_code=403)
    else:
        response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def form_page(request: Request, values: dict, errors: dict, status: int = 200):
    context = {"values": values, "errors": errors, "limits": LIMITS, "examples": EXAMPLES}
    return templates.TemplateResponse(request, "form.html", context, status_code=status)


@app.get("/")
def show_form(request: Request, example: str = ""):
    return form_page(request, EXAMPLES.get(example, {}), {})


@app.post("/tickets")
def create_ticket(
    request: Request,
    name: str = Form(""),
    company: str = Form(""),
    message: str = Form(""),
):
    # Browsers submit CRLF; normalise so length limits and demo matching see what was typed.
    raw = {"name": name, "company": company, "message": message}
    values = {k: v.replace("\r\n", "\n").strip() for k, v in raw.items()}
    # Single-line fields stay single-line: they end up in the header of the outbox file.
    values |= {k: " ".join(values[k].split()) for k in ("name", "company")}
    errors = {
        field: f"Please enter {low} to {high} characters."
        for field, (low, high) in LIMITS.items()
        if not low <= len(values[field]) <= high
    }
    if errors:
        return form_page(request, values, errors, status=422)

    # Saved before the model call, so a slow or failing model never loses a ticket.
    ticket_id = pipeline.receive(values)
    pipeline.process(ticket_id, values)
    return RedirectResponse(f"/panel/{ticket_id}", status_code=303)


@app.get("/panel")
def panel(request: Request):
    with db.connect() as conn:
        tickets = conn.execute("SELECT * FROM tickets ORDER BY id DESC").fetchall()
    return templates.TemplateResponse(request, "panel.html", {"tickets": tickets})


def ticket_page(request: Request, ticket_id: int, refusal: str = "", status: int = 200):
    with db.connect() as conn:
        ticket = db.get_ticket(conn, ticket_id)
        events = conn.execute(
            "SELECT * FROM audit_log WHERE ticket_id = ? ORDER BY id", (ticket_id,)
        ).fetchall()
    if ticket is None:
        raise HTTPException(404, "Ticket not found")
    outbox = review.outbox_file(ticket_id)
    context = {
        "t": ticket,
        "events": events,
        "refusal": refusal,
        "content_hash": review.content_hash(ticket),
        "closed": ticket["status"] in review.CLOSED,
        "outbox_name": outbox.name,
        "outbox_text": outbox.read_text(encoding="utf-8") if outbox.exists() else None,
        **{k: json.loads(ticket[k]) for k in ("retrieved", "draft_sources", "violations")},
    }
    return templates.TemplateResponse(request, "ticket.html", context, status_code=status)


@app.get("/panel/{ticket_id}")
def ticket_detail(request: Request, ticket_id: int):
    return ticket_page(request, ticket_id)


def act(request: Request, ticket_id: int, action, *args):
    try:
        action(ticket_id, *args)
    except review.Refused as refusal:
        return ticket_page(request, ticket_id, str(refusal), status=409)
    return RedirectResponse(f"/panel/{ticket_id}", status_code=303)


CSRF = [Depends(require_csrf)]


@app.post("/panel/{ticket_id}/approve", dependencies=CSRF)
def approve(request: Request, ticket_id: int, content_hash: str = Form("")):
    return act(request, ticket_id, review.approve, content_hash)


@app.post("/panel/{ticket_id}/edit", dependencies=CSRF)
def edit(
    request: Request,
    ticket_id: int,
    reply: str = Form(""),
    sources: list[str] = Form([]),  # noqa: B008
):
    text = reply.replace("\r\n", "\n").strip()
    return act(request, ticket_id, review.edit, text, sources)


@app.post("/panel/{ticket_id}/reject", dependencies=CSRF)
def reject(request: Request, ticket_id: int):
    return act(request, ticket_id, review.reject)


@app.post("/panel/{ticket_id}/send", dependencies=CSRF)
def send(request: Request, ticket_id: int):
    return act(request, ticket_id, review.send)

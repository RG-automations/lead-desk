from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import db, llm
from app.examples import EXAMPLES

LIMITS = {"name": (1, 80), "company": (1, 120), "message": (10, 4000)}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
# Rejects foreign Host headers, which blocks DNS-rebinding attacks on a loopback service.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals.update(demo_mode=lambda: not llm.api_key(), model=llm.MODEL)


@app.middleware("http")
async def security_headers(request: Request, call_next):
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
    errors = {
        field: f"Please enter {low} to {high} characters."
        for field, (low, high) in LIMITS.items()
        if not low <= len(values[field]) <= high
    }
    if errors:
        return form_page(request, values, errors, status=422)

    # Saved before the model call, so a slow or failing model never loses a ticket.
    with db.connect() as conn:
        ticket_id = conn.execute(
            "INSERT INTO tickets (created_at, name, company, message, status) "
            "VALUES (?, ?, ?, ?, 'new')",
            (db.now(), values["name"], values["company"], values["message"]),
        ).lastrowid

    result, source = llm.classify(**values)
    with db.connect() as conn:
        conn.execute(
            "UPDATE tickets SET status = ?, category = ?, urgency = ?, purchase_intent = ?, "
            "ai_source = ? WHERE id = ?",
            (
                "classified" if result else "needs_manual",
                result.category if result else None,
                result.urgency if result else None,
                result.purchase_intent if result else None,
                source,
                ticket_id,
            ),
        )
    return RedirectResponse(f"/panel/{ticket_id}", status_code=303)


@app.get("/panel")
def panel(request: Request):
    with db.connect() as conn:
        tickets = conn.execute("SELECT * FROM tickets ORDER BY id DESC").fetchall()
    return templates.TemplateResponse(request, "panel.html", {"tickets": tickets})


@app.get("/panel/{ticket_id}")
def ticket_detail(request: Request, ticket_id: int):
    with db.connect() as conn:
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if ticket is None:
        raise HTTPException(404, "Ticket not found")
    return templates.TemplateResponse(request, "ticket.html", {"t": ticket})

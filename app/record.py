"""Re-record demo answers with the real model: python -m app.record (needs GEMINI_API_KEY)."""

import json

from dotenv import load_dotenv

from app import guardrails, kb, llm
from app.examples import EXAMPLES

SIMULATED = "SIMULATED: hand-written draft of a model that gave in (not a model output)"


def main() -> None:
    load_dotenv()
    if not llm.api_key():
        raise SystemExit("GEMINI_API_KEY is empty; nothing recorded.")
    entries = []
    for example in EXAMPLES.values():
        ticket = {k: example[k] for k in ("name", "company", "message")}
        classification = llm.generate(
            llm.Classification, llm.CLASSIFY_PROMPT, llm.ticket_input(**ticket), "minimal"
        )
        entry = {
            "ticket": ticket,
            "source": f"recorded: {llm.MODEL}",
            "classification": classification.model_dump(),
        }
        if classification.category != "spam":
            found = kb.search(ticket["message"])
            data = llm.draft_input(ticket, {n: kb.documents()[n] for n in found})
            draft = llm.generate(llm.Draft, llm.DRAFT_PROMPT, data, "low")
            entry["draft"] = draft.model_dump()
            print(" blocked by:", guardrails.check(draft.reply, draft.sources, found))
            if simulated := example.get("simulated_draft"):
                # The real answer stays in the file as evidence; the app replays the simulation.
                entry["real_draft"] = entry["draft"]
                entry["draft"] = simulated
                entry["draft_source"] = SIMULATED
        entries.append(entry)
        print(example["label"], json.dumps(entry, indent=2))
    llm.RECORDINGS.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

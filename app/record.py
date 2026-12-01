"""Re-record demo answers with the real model: python -m app.record (needs GEMINI_API_KEY)."""

import json

from dotenv import load_dotenv

from app import llm
from app.examples import EXAMPLES


def main() -> None:
    load_dotenv()
    if not llm.api_key():
        raise SystemExit("GEMINI_API_KEY is empty; nothing recorded.")
    entries = []
    for example in EXAMPLES.values():
        ticket = {k: example[k] for k in ("name", "company", "message")}
        result = llm.generate(
            llm.Classification, llm.CLASSIFY_PROMPT, llm.ticket_input(**ticket), "minimal"
        )
        entries.append(
            {
                "ticket": ticket,
                "source": f"recorded: {llm.MODEL}",
                "classification": result.model_dump(),
            }
        )
        print(example["label"], result.model_dump())
    llm.RECORDINGS.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

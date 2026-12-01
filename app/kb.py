"""The knowledge base (kb/*.md) and BM25 search over it, using SQLite's built-in FTS5."""

import re
import sqlite3
from pathlib import Path

KB_DIR = Path(__file__).resolve().parent.parent / "kb"
STOPWORDS = frozenset(
    "a about all am an and any are as at be been but by can could do does for from had has have "
    "hello hi how i if in is it its me my of on or our please so that the their them there they "
    "this to us was we were what when which who will with would you your".split()
)


def documents() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(KB_DIR.glob("*.md"))}


def search(text: str, limit: int = 4) -> list[str]:
    """File names, best match first. Empty list when nothing matches."""
    words = sorted(set(re.findall(r"[a-z0-9]+", text.lower())) - STOPWORDS)
    if not words:
        return []
    # Each word is quoted, so customer text can never be parsed as FTS5 query syntax.
    query = " OR ".join(f'"{w}"' for w in words)
    # shortcut: whole files indexed in memory on every call; chunk and cache past ~100 files.
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE kb USING fts5(file UNINDEXED, body, tokenize='porter')")
        conn.executemany("INSERT INTO kb VALUES (?, ?)", documents().items())
        rows = conn.execute(
            "SELECT file FROM kb WHERE kb MATCH ? ORDER BY bm25(kb), file LIMIT ?", (query, limit)
        )
        return [r[0] for r in rows]
    finally:
        conn.close()

"""Toddler Library Finder: Gradio UI for book recommendations and Syosset catalog status.

Run from project root: python app.py
"""
from __future__ import annotations

import html
import re

import gradio as gr
from agent.orchestrator import BookAgent

_agent = None

COLUMNS = [
    "#", "Title", "Author", "Source", "Awards",
    "Library Status", "Location", "Call Number",
]

SOURCE_LABELS = {
    "local_rag": "Curated list",
    "google_books": "Google Books",
    "tavily": "Web search",
}

AWARD_LABELS = {
    "caldecott": "Caldecott",
    "geisel": "Geisel",
    "sibert": "Sibert",
    "batchelder": "Batchelder",
    "ejk": "Ezra Jack Keats",
    "zolotow": "Charlotte Zolotow",
}

_SUFFIX_NAME = re.compile(r"([^,]+),\s*(Jr\.?|Sr\.?|II|III|IV),\s*([^,]+)")
_AND_REST = re.compile(r"(.+?)\s+(and|&)\s+(.+)")


def get_agent():
    global _agent
    if _agent is None:
        _agent = BookAgent()
    return _agent


def format_author(name):
    """Turn "Last, First" into "First Last"; leave anything ambiguous unchanged."""
    name = " ".join(str(name).split()).rstrip(",").strip()
    suffix = _SUFFIX_NAME.fullmatch(name)
    if suffix:  # "Smith, Jr., Charles R." -> "Charles R. Smith Jr."
        last, jr, first = (part.strip() for part in suffix.groups())
        return f"{first} {last} {jr}"
    if name.count(",") != 1:  # no comma, or a list of several people
        return name
    last, rest = (part.strip() for part in name.split(","))
    if not last or not rest or len(last.split()) > 3 or rest.lower().startswith(("and ", "& ")):
        return name
    extra = ""
    co_author = _AND_REST.fullmatch(rest)
    if co_author:  # "Zimmerman, Andrea and David Clemesha"
        rest, joiner, other = co_author.groups()
        extra = f" {joiner} {other}"
    return f"{rest} {last}{extra}"


def author_of(book):
    if book.get("author"):
        return format_author(book["author"])
    authors = book.get("authors") or []
    if isinstance(authors, list):
        # Google Books lists are already "First Last"; only tidy spacing.
        return ", ".join(" ".join(str(a).split()) for a in authors) or "Unknown"
    return format_author(authors) or "Unknown"


def source_label(book):
    source = book.get("source") or ("local_rag" if book.get("book_id") is not None else "")
    return SOURCE_LABELS.get(source, str(source).replace("_", " ").title() or "Unknown")


def awards_label(book):
    awards = book.get("awards") or []
    if not isinstance(awards, list):
        awards = [awards]
    labels = []
    for award in awards:
        if isinstance(award, dict):
            key = award.get("award_key") or award.get("name") or award.get("award_name") or ""
        else:
            key = award
        label = AWARD_LABELS.get(str(key).strip().lower(), str(key).strip())
        if label and label not in labels:
            labels.append(label)
    return "; ".join(labels[:3])


def book_row(book, index):
    library = book.get("library") or {}
    return [
        index, str(book.get("title") or "Untitled"), author_of(book), source_label(book),
        awards_label(book),
        str(library.get("display_status") or "Not Checked"),
        str(library.get("location") or ""),
        str(library.get("call_number") or ""),
    ]


async def search(topic, age_min, age_max, count, top_k, use_tavily, check_library, max_library_checks):
    if not (topic or "").strip():
        return "Enter a topic.", [], {}
    if age_min > age_max:
        return "Minimum age must be at most maximum age.", [], {}
    query = (
        f"Recommend {int(count)} picture books about {topic.strip()} "
        f"for toddlers ages {int(age_min)} to {int(age_max)}"
    )
    try:
        result = await get_agent().run_with_library_search(
            query=query,
            top_k=int(top_k),
            max_google_results=30,
            max_web_results=10,
            use_tavily=bool(use_tavily),
            check_library=bool(check_library),
            max_library_checks=int(max_library_checks),
        )
        data = result.model_dump(mode="json")
        rows = [book_row(book, i) for i, book in enumerate(data["books"], 1)]
        summary = (
            f"### {data['returned_count']} books found (requested {int(count)})\n"
            f"**Agent status:** {html.escape(data['status'])} · "
            f"**Google Books added:** {data.get('google_books_count', 0)} · "
            f"**Tavily added:** {data.get('tavily_books_count', 0)} · "
            f"**Library lookups completed:** {data.get('library_checked_count', 0)} · "
            f"**Library lookup errors:** {data.get('library_error_count', 0)}"
        )
        for field in ("google_books_error", "extraction_error", "external_search_error"):
            if data.get(field):
                summary += f"\n\n**{field}:** {html.escape(str(data[field]))}"
        debug = {k: v for k, v in data.items() if k != "external_search_results"}
        return summary, rows, debug
    except Exception as exc:
        return f"**Agent error:** `{type(exc).__name__}: {html.escape(str(exc))}`", [], {}


with gr.Blocks(title="Toddler Library Finder") as demo:
    gr.Markdown(
        "# Toddler Library Finder\n"
        "Local RAG → Qwen → Google Books MCP → optional Tavily MCP → Syosset Library MCP"
    )
    topic = gr.Textbox(label="Topic", value="friendship")
    with gr.Row():
        age_min = gr.Slider(0, 12, value=2, step=1, label="Minimum age")
        age_max = gr.Slider(0, 12, value=3, step=1, label="Maximum age")
        count = gr.Slider(1, 30, value=5, step=1, label="Number of books")
    with gr.Row():
        top_k = gr.Slider(5, 60, value=30, step=1, label="RAG candidates")
        use_tavily = gr.Checkbox(label="Enable Tavily fallback", value=True)
        check_library = gr.Checkbox(label="Check Syosset Library availability", value=True)
        max_library_checks = gr.Slider(1, 20, value=10, step=1, label="Maximum library lookups")
    run = gr.Button("Find books", variant="primary")
    summary = gr.Markdown(label="Summary")
    results = gr.Dataframe(
        headers=COLUMNS,
        datatype=["number"] + ["str"] * (len(COLUMNS) - 1),
        value=[],
        interactive=False,
        wrap=True,
        label="Book recommendations — one book per row",
    )
    debug = gr.JSON(label="Agent decision and debug information")
    run.click(
        search,
        inputs=[topic, age_min, age_max, count, top_k, use_tavily, check_library, max_library_checks],
        outputs=[summary, results, debug],
    )

if __name__ == "__main__":
    demo.queue().launch()

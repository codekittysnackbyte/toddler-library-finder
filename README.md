# Toddler Library Finder

An AI agent that recommends picture books for toddlers on any topic, then checks
whether each book is available at the Syosset Public Library.

![Toddler Library Finder demo](docs/screenshot.png)

## How it works

Given a request like *"10 picture books about cold weather for ages 2–3"*, the agent:

1. **Searches a local book database first (RAG).** 1,307 curated books stored in
   SQLite, with semantic search over a ChromaDB index
   (`all-MiniLM-L6-v2` embeddings). 1,111 books are linked to six children's book
   awards: Caldecott, Geisel, Sibert, Batchelder, Ezra Jack Keats and Charlotte Zolotow.
2. **Decides whether the local results are enough.** A local LLM (Qwen 3 4B via
   Ollama) checks the results against the request: topic, age range, number of
   books, awards.
3. **Looks further when they aren't.**
   - **Google Books** through a custom MCP server
   - **Tavily web search** through Tavily's hosted MCP server, as a fallback; the
     LLM pulls book titles and authors out of the web results
4. **Checks library availability.** A custom MCP server queries the Syosset Public
   Library catalog for each book's status, location and call number.

```
User request
   │
   ▼
Local RAG (SQLite + ChromaDB) ──► Sufficiency check (Qwen via Ollama)
                                        │ not enough
                                        ▼
                         Google Books MCP ──► Tavily MCP (fallback)
                                        │
                                        ▼
                         Syosset Library MCP ──► Results table (Gradio)
```

### Library status

| Status | Meaning |
|---|---|
| Available | The library has the book and at least one copy is on the shelf |
| Unavailable | The library has the book, but no copy is on the shelf right now (checked out, on hold or in transit) |
| Not Found | No catalog record passed the strict title + author match |

Matching is deliberately strict so the app never reports the wrong book as
available, so "Not Found" can also mean the record exists but didn't match.

## Project structure

| Path | Purpose |
|---|---|
| `app.py` | Gradio web interface |
| `agent/` | Orchestrator, sufficiency evaluator, web-result book extractor |
| `retrieval/` | SQLite + ChromaDB retriever |
| `llm/` | Ollama client with structured (Pydantic) outputs |
| `mcp_servers/` | MCP servers for Google Books and the Syosset Library catalog |
| `mcp_clients/` | MCP clients (Google Books, Tavily, Syosset Library) |
| `scripts/` | Data pipeline: PDF extraction, award list import and validation, Google Books enrichment, embedding build |
| `data/` | `books.db` (SQLite) and `chroma/` (vector index) |
| `docs/` | Screenshot |

## Running locally

Requires Python 3.12 and [Ollama](https://ollama.com).

```bash
git clone https://github.com/codekittysnackbyte/toddler-library-finder.git
cd toddler-library-finder
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

ollama pull qwen3:4b-instruct-2507-q8_0

export TAVILY_API_KEY=...         # for the web-search fallback
export GOOGLE_BOOKS_API_KEY=...   # for Google Books discovery

python app.py
```

Then open http://127.0.0.1:7860.

## Data sources

- **Curated book list** (shown as "Curated list" in the app): a hand-built list
  that started from picture books recommended in Busy Toddler's
  [*Playing Preschool*](https://busytoddler.com) curriculum (Year 1 and Year 2),
  plus books I added manually from web searches. The app doesn't record which
  of these sources a book came from.
- **Awards:** official honor lists for the Caldecott, Geisel, Sibert, Batchelder,
  Ezra Jack Keats and Charlotte Zolotow awards.
- **Metadata:** descriptions, ISBNs and other details from the Google Books API.

The source PDFs aren't included in this repository.

## What I learned

**Turning messy sources into structured data took the most time and patience.**
The book lists came from PDFs, award websites and an API, each in a different
format. Extracting, matching, validating and repairing them before they went
into one SQLite database took far longer than building the agent itself. (The
`scripts/` folder shows the steps.) I'd like to explore more efficient ways to
do this kind of data work.

**Use an LLM only where it's needed.** Much of the pipeline and the agent's
workflow runs on plain code and traditional tools: SQL, rule-based matching,
scripted validation. The model's reasoning is saved for the steps that need
it, such as judging whether search results answer the request and pulling
book details out of web pages. That keeps the system faster, cheaper and
easier to debug.

## Notes

- The Syosset Library lookup uses the library catalog's public search endpoint;
  it isn't an official API.

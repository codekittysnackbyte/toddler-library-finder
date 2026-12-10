"""Integration test using the real RAG + Qwen + Tavily MCP components.

Run:
    python -m scripts.test_agent_tavily "Recommend 20 books about friendship for toddlers" --top-k 30
"""
import argparse
import asyncio
import json

from agent.orchestrator import BookAgent


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("query")
    parser.add_argument("--top-k", type=int, default=30)
    parser.add_argument("--max-web-results", type=int, default=10)
    args = parser.parse_args()

    result = await BookAgent().run_with_external_search(
        args.query, top_k=args.top_k, max_web_results=args.max_web_results
    )
    print("\n=== AGENT ROUTING SUMMARY ===")
    print("Status:", result.status)
    print("Requested:", result.decision.requested_count)
    print("Local books accepted:", result.returned_count)
    print("Additional books needed:", result.missing_count)
    print("Tavily called:", result.external_search_performed)
    print("Local titles:", [b.get("title") for b in result.books])
    if result.external_search_query:
        print("External query:", result.external_search_query)
    if result.external_search_error:
        print("External error:", result.external_search_error)
    if result.external_search_results is not None:
        print("\n=== RAW TAVILY EVIDENCE (NOT YET VERIFIED BOOKS) ===")
        print(json.dumps(result.external_search_results, ensure_ascii=False, indent=2, default=str))
    if result.status in ("evaluation_error", "external_search_error"):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())

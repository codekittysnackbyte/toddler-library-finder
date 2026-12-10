
"""
Standalone test for Tavily MCP.

Run:
    python -m scripts.test_tavily_mcp

Does not require RAG, ChromaDB, Qwen, or Gradio.
"""

import asyncio
import json
import os
import sys

from mcp_clients.tavily_client import TavilyMCPClient


def print_nested_errors(error, indent=0):
    """
    Display the underlying exceptions hidden inside
    MCP/AnyIO ExceptionGroup errors.
    """

    if isinstance(error, BaseExceptionGroup):
        for nested in error.exceptions:
            print_nested_errors(nested, indent + 2)
    else:
        print(
            " " * indent
            + f"{type(error).__name__}: {error}"
        )


async def main():
    print("=" * 60)
    print("TAVILY MCP CONNECTION TEST")
    print("=" * 60)

    if not os.getenv("TAVILY_API_KEY"):
        print("ERROR: TAVILY_API_KEY is not configured.")
        return 1

    query = (
        "Best award-winning picture books about "
        "friendship for toddlers ages 2 to 4"
    )

    print(f"\nSearch query: {query}")
    print("\nConnecting to Tavily MCP server...\n")

    client = TavilyMCPClient()

    try:
        result = await client.search(
            query=query,
            max_results=5,
            search_depth="basic",
            debug=True,
        )

        print("\n" + "=" * 60)
        print("NORMALIZED SEARCH RESULTS")
        print("=" * 60)

        print(
            json.dumps(
                result,
                indent=2,
                ensure_ascii=False,
                default=str,
            )
        )

        print("\n" + "=" * 60)
        print("TEST PASSED")
        print("=" * 60)

        return 0

    except Exception as error:
        print("\n" + "=" * 60)
        print("TEST FAILED")
        print("=" * 60)

        print(
            f"Error type: {type(error).__name__}"
        )
        print(
            f"Error message: {error}"
        )

        print("\nUnderlying errors:")
        print_nested_errors(error)

        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

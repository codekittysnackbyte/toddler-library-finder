"""Fast routing tests without Ollama, Chroma, API keys, or network.
Run: python -m scripts.test_agent_tavily_routing
"""
import asyncio
from agent.orchestrator import BookAgent
from agent.sufficiency_evaluator import SufficiencyDecision


class Retriever:
    def search(self, query, top_k):
        return [{"book_id": i, "title": f"Local Book {i}", "awards": []} for i in range(1, 6)]


class Evaluator:
    def __init__(self, sufficient=False, error=False):
        self.sufficient, self.error = sufficient, error

    def evaluate(self, query, books):
        return SufficiencyDecision(
            sufficient=self.sufficient and not self.error,
            reason="test",
            relevant_book_ids=[1, 2, 3, 4, 5],
            requested_count=20,
            retrieved_count=5,
            needs_external_search=not self.sufficient and not self.error,
            status="llm_error" if self.error else "evaluated",
        )


class Tavily:
    def __init__(self):
        self.calls = []

    async def search(self, **kwargs):
        self.calls.append(kwargs)
        return {"source": "tavily", "content": ["sample web evidence"]}


async def main():
    tavily = Tavily()
    agent = BookAgent(retriever=Retriever(), evaluator=Evaluator(), tavily_client=tavily)
    result = await agent.run_with_external_search("Recommend 20 books about friendship")
    assert result.missing_count == 15
    assert result.returned_count == 5
    assert result.external_search_performed
    assert "15 ADDITIONAL" in tavily.calls[0]["query"]
    assert len(tavily.calls) == 1

    tavily = Tavily()
    agent = BookAgent(retriever=Retriever(), evaluator=Evaluator(sufficient=True), tavily_client=tavily)
    result = await agent.run_with_external_search("Recommend 20 books about friendship")
    assert not result.external_search_performed and not tavily.calls

    tavily = Tavily()
    agent = BookAgent(retriever=Retriever(), evaluator=Evaluator(error=True), tavily_client=tavily)
    result = await agent.run_with_external_search("Recommend 20 books about friendship")
    assert result.status == "evaluation_error" and not tavily.calls
    print("PASS: insufficient -> Tavily; sufficient -> skip; Qwen error -> skip")


if __name__ == "__main__":
    asyncio.run(main())

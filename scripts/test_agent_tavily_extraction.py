"""Offline extraction test: python -m scripts.test_agent_tavily_extraction"""
import asyncio
from types import SimpleNamespace
from agent.external_book_extractor import ExternalBookExtractor
from agent.orchestrator import BookAgent
from agent.sufficiency_evaluator import SufficiencyDecision


class FakeLLM:
    def generate_structured(self, **kwargs):
        from agent.external_book_extractor import ExtractionResponse, ExtractedBook
        return ExtractionResponse(books=[
            ExtractedBook(title='Frog and Toad Are Friends', author='Arnold Lobel'),
            ExtractedBook(title='Invented Book', author='Fake Author'),
        ])


class FakeRetriever:
    def search(self, query, top_k=20):
        return [{'book_id': 1, 'title': 'Little Blue and Little Yellow', 'author': 'Leo Lionni', 'awards': []}]


class FakeEvaluator:
    def evaluate(self, query, books):
        return SufficiencyDecision(
            sufficient=False, reason='Need one more book', relevant_book_ids=[1],
            requested_count=2, retrieved_count=1, needs_external_search=True,
        )


class FakeTavily:
    async def search(self, **kwargs):
        return {'content': [{'results': [
            {'url': 'https://example.org/friendship', 'title': 'Friendship books',
             'content': 'Frog and Toad Are Friends by Arnold Lobel is a friendship story.'}
        ]}]}


async def main():
    agent = BookAgent(
        retriever=FakeRetriever(), evaluator=FakeEvaluator(),
        tavily_client=FakeTavily(), book_extractor=ExternalBookExtractor(llm=FakeLLM()),
    )
    result = await agent.run_with_book_extraction('Recommend 2 friendship books')
    assert result.status == 'books_extracted', result.model_dump()
    assert result.returned_count == 2
    assert result.external_books_count == 1
    assert result.missing_count == 0
    assert result.books[1]['source_url'] == 'https://example.org/friendship'
    assert all(book['title'] != 'Invented Book' for book in result.books)
    print('PASS: Tavily evidence -> Qwen extraction -> grounded validation -> merge')


if __name__ == '__main__':
    asyncio.run(main())

"""Reusable, synchronous Ollama client for structured LLM responses."""

from typing import TypeVar

from ollama import Client
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

DEFAULT_MODEL = "qwen3:4b-instruct-2507-q8_0"


class OllamaClient:
    """Share model configuration and Pydantic response validation across tasks."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        host: str = "http://127.0.0.1:11434",
        timeout: float = 120.0,
    ) -> None:
        self.model = model
        self.client = Client(host=host, timeout=timeout)

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        num_ctx: int = 8192,
    ) -> T:
        """Ask Ollama for a JSON response and validate it with Pydantic.

        Raises an Ollama connection/API exception or Pydantic validation error
        if the call fails. Callers decide how to handle those failures.
        """
        response = self.client.chat(
            model=self.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            format=response_model.model_json_schema(),
            options={"temperature": 0, "num_ctx": num_ctx},
        )
        return response_model.model_validate_json(response.message.content)

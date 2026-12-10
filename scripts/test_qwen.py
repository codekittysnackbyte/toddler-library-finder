from ollama import chat
from pydantic import BaseModel
from typing import Literal


class BookMatch(BaseModel):
    decision: Literal["same_work", "different_work", "uncertain"]
    reason: str


response = chat(
    model="qwen3:4b-instruct-2507-q8_0",
    messages=[
        {
            "role": "system",
            "content": (
                "You are a bibliographic identity matcher. "
                "Determine whether two records refer to the same "
                "literary work, even if they are different editions. "
                "Do not guess when evidence is insufficient."
            ),
        },
        {
            "role": "user",
            "content": (
                "Book A: Tops & Bottoms by Janet Stevens\n"
                "Book B: Tops and Bottoms by Janet Stevens"
            ),
        },
    ],
    format=BookMatch.model_json_schema(),
    options={"temperature": 0},
)

result = BookMatch.model_validate_json(response.message.content)

print(result.model_dump_json(indent=2))
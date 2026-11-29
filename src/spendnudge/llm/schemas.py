import json

from spendnudge.domain.models import Category

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {"category": {"type": "string", "enum": [c.value for c in Category]}},
    "required": ["category"],
}


def parse_category(body: object) -> Category | None:
    """Category from a Gemini generateContent reply, or None if the reply is blocked, empty or off-schema."""
    try:
        text = body["candidates"][0]["content"]["parts"][0]["text"]
        return Category(json.loads(text)["category"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None

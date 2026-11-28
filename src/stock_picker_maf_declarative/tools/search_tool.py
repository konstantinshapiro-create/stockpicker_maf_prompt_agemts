import os
from typing import Annotated

import requests
from pydantic import Field

SERPER_URL = "https://google.serper.dev/search"


def search_web(
    query: Annotated[str, Field(description="The search query text.")],
) -> str:
    """Search Google for real-time news and facts using the Serper API. Use this whenever you need up-to-date information."""
    api_key = os.getenv("SERPER_API_KEY")
    if not api_key:
        return "Error: SERPER_API_KEY environment variable is missing."

    try:
        response = requests.post(
            SERPER_URL,
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json={"q": query, "gl": "us", "hl": "en", "num": 8},
            timeout=15,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as e:
        return f"Error searching for '{query}': {e}"

    results = [
        f"Title: {item.get('title')}\nLink: {item.get('link')}\nDate: {item.get('date', 'n/a')}\nSnippet: {item.get('snippet')}"
        for item in data.get("organic", [])
    ]
    return "\n---\n".join(results) if results else f"No results found for '{query}'."

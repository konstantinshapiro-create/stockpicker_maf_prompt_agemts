import os
from typing import Annotated

import requests
from pydantic import Field

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"

# The model sometimes issues the same tool call more than once in a turn; send each message only once.
_sent: set[str] = set()


def send_push_notification(
    message: Annotated[str, Field(description="The message to be sent to the user.")],
) -> str:
    """Send a push notification to the user."""
    if message in _sent:
        return '{"notification": "already sent"}'
    _sent.add(message)
    print(f"Push: {message}")
    pushover_user = os.getenv("PUSHOVER_USER")
    pushover_token = os.getenv("PUSHOVER_TOKEN")
    if not pushover_user or not pushover_token:
        return '{"notification": "skipped", "reason": "PUSHOVER_USER / PUSHOVER_TOKEN not set"}'

    try:
        payload = {"user": pushover_user, "token": pushover_token, "message": message}
        requests.post(PUSHOVER_URL, data=payload, timeout=10).raise_for_status()
    except Exception as e:
        return f'{{"notification": "failed", "reason": "{e}"}}'
    return '{"notification": "ok"}'

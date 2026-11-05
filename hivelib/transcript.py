"""Reads the conversational part of Claude Code JSONL transcripts."""
import json

MAX_USER_CHARS = 4000
MAX_ASSISTANT_CHARS = 1500
NOISE_PREFIXES = ("<command-", "<local-command", "<system-reminder", "Caveat:")


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # tool results and thinking are left out on purpose
        return "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
    return ""


def message_from(record):
    """Return (role, text) for a real chat message, otherwise None."""
    role = record.get("type")
    if role not in ("user", "assistant") or record.get("isSidechain") or record.get("isMeta"):
        return None
    text = _text_of((record.get("message") or {}).get("content")).strip()
    if not text or text.startswith(NOISE_PREFIXES):
        return None
    limit = MAX_USER_CHARS if role == "user" else MAX_ASSISTANT_CHARS
    return role, text[:limit]


def read_since(path, offset, budget):
    """Read complete lines from a byte offset.

    Returns (messages, new_offset, budget_reached). Stops at the character budget, and
    a line still being written stays unread until the next call.
    """
    messages, used = [], 0
    with open(path, "rb") as source:
        source.seek(offset)
        for raw in source:
            if not raw.endswith(b"\n"):
                break
            try:
                message = message_from(json.loads(raw))
            except ValueError:
                message = None
            if message:
                if messages and used + len(message[1]) > budget:
                    return messages, offset, True
                messages.append(message)
                used += len(message[1])
            offset += len(raw)
    return messages, offset, False

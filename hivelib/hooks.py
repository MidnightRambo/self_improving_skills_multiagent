"""Claude Code hooks. They register sessions and deliver knowledge to running agents.

A hook failure must never disturb a working session, so every error ends in exit 0.
Texts injected here are phrased as facts, as Claude Code recommends for additionalContext.
"""
import json
import sys
from pathlib import Path

from .store import MISSING, Store, title_of, visible_to

CONTEXT_BUDGET = 9000  # Claude Code caps additionalContext at 10,000 characters
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def session_file(store, session_id):
    return store.state / "sessions" / f"{session_id}.json"


def load_session(store, payload, agent):
    path = session_file(store, payload["session_id"])
    try:
        session = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        session = {"agent": agent, "seen_seq": store.latest_seq()}
    session["transcript_path"] = payload.get("transcript_path") or session.get("transcript_path")
    return session


def save_session(store, payload, session):
    path = session_file(store, payload["session_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(session), encoding="utf-8")


def snapshot(store, agent):
    """Everything an agent gets at session start, within the context budget."""
    parts = [f"Hive knowledge base for agent '{agent}'. Current content:"]
    used = len(parts[0])
    listed_only = []
    for file in store.files(agent):
        text, digest = store.read(file)
        block = f"\n--- {file} (hash {digest}) ---\n{text.strip()}\n"
        if used + len(block) > CONTEXT_BUDGET:
            listed_only.append(f"- {file}: {title_of(text, file)}")
            continue
        parts.append(block)
        used += len(block)
    if len(parts) == 1:
        parts.append("The knowledge base has no entries yet.")
    if listed_only:
        parts.append("\nFiles not shown here for space, available through `kb read`:")
        parts.extend(listed_only)
    return "\n".join(parts)


def updates(store, agent, seen_seq):
    """Changes by others since seen_seq, as text, plus the new position in the log."""
    entries = store.entries(after=seen_seq)
    if not entries:
        return None, seen_seq
    latest = entries[-1]["seq"]
    relevant = [e for e in entries if e["agent"] != agent and visible_to(agent, e["file"])]
    if not relevant:
        return None, latest
    lines = ["Hive knowledge changed since this agent last saw it:"]
    used = len(lines[0])
    for entry in relevant:
        head = f"- {entry['file']} ({entry['agent']}): {entry['summary'] or 'updated'}"
        line = head
        if entry["new"] == MISSING:
            line += " [file removed]"
        elif entry["added"]:
            line += "\n" + "\n".join("    " + l for l in entry["added"].splitlines())
        if used + len(line) > CONTEXT_BUDGET:
            line = head + " [full text through `kb read`]"
        lines.append(line)
        used += len(line)
    return "\n".join(lines), latest


def emit_context(event, text):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}))


def on_session_start(store, payload, agent):
    session = load_session(store, payload, agent)
    session["seen_seq"] = store.latest_seq()
    save_session(store, payload, session)
    emit_context("SessionStart", snapshot(store, agent))


def on_sync(store, payload, agent, event):
    session = load_session(store, payload, agent)
    text, session["seen_seq"] = updates(store, agent, session["seen_seq"])
    save_session(store, payload, session)
    if text:
        emit_context(event, text)


def on_pre_tool(store, payload):
    """Direct edits would bypass the hash check, so they are refused."""
    if payload.get("tool_name") not in EDIT_TOOLS:
        return
    tool_input = payload.get("tool_input") or {}
    target = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not target:
        return
    resolved = (Path(payload.get("cwd") or ".") / target).resolve()
    if resolved.is_relative_to(store.knowledge.resolve()):
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "Knowledge files change only through `kb write`, which checks the hash. "
                "The command is described in CLAUDE.local.md."
            ),
        }}))


def run(event, agent):
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        store = Store()
        if event == "session-start":
            on_session_start(store, payload, agent)
        elif event == "prompt":
            on_sync(store, payload, agent, "UserPromptSubmit")
        elif event == "post-tool":
            on_sync(store, payload, agent, "PostToolUse")
        elif event == "pre-tool":
            on_pre_tool(store, payload)
    except Exception as error:  # noqa: BLE001 - see module docstring
        print(f"hive hook {event}: {error}", file=sys.stderr)
    return 0

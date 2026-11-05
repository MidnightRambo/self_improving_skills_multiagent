"""The third agent: reads the chats at intervals and maintains the knowledge base.

The model runs without any tools and only returns JSON. All writes happen here,
through the same hash check the other agents use. A chat position only moves forward
after a cycle fully succeeded, so a failed cycle is simply repeated.
"""
import json
import shutil
import subprocess
import time

from .store import Conflict, Store, load_config
from .transcript import read_since

CLAUDE_TIMEOUT_SECONDS = 600


def log(store, text):
    line = f"{time.strftime('%H:%M:%S')} {text}"
    print(line, flush=True)
    store.state.mkdir(parents=True, exist_ok=True)
    with open(store.state / "curator.log", "a", encoding="utf-8") as out:
        out.write(line + "\n")


def load_cursors(store):
    try:
        return json.loads((store.state / "cursors.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_cursors(store, cursors):
    (store.state / "cursors.json").write_text(json.dumps(cursors, indent=1), encoding="utf-8")


def sessions(store):
    for path in sorted((store.state / "sessions").glob("*.json")):
        try:
            session = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:  # a hook is writing it right now, the next cycle sees it
            continue
        if session.get("transcript_path"):
            yield session


def collect(store, cursors, budget):
    """Gather new messages. Returns (digest, new_cursors, budget_reached).

    The digest is None when the person said nothing new.
    """
    new_cursors, sections = dict(cursors), []
    has_user_input = budget_reached = False
    for session in sessions(store):
        path = session["transcript_path"]
        try:
            messages, offset, reached = read_since(path, cursors.get(path, 0), budget)
        except FileNotFoundError:
            continue
        new_cursors[path] = offset
        budget_reached = budget_reached or reached
        budget -= sum(len(text) for _, text in messages)
        if messages:
            has_user_input = has_user_input or any(role == "user" for role, _ in messages)
            lines = [f"[{'PERSON' if role == 'user' else 'AGENT'}] {text}" for role, text in messages]
            sections.append(f"## Chat of agent '{session['agent']}'\n\n" + "\n\n".join(lines))
    return ("\n\n".join(sections) if has_user_input else None), new_cursors, budget_reached


def build_prompt(store, digest):
    parts = [(store.root / "prompts" / "curator.md").read_text(encoding="utf-8")]
    parts.append("\n# Knowledge base\n")
    files = store.files()
    for file in files:
        text, file_hash = store.read(file)
        parts.append(f"=== {file} (hash {file_hash}) ===\n{text}\n")
    if not files:
        parts.append("(empty)\n")
    parts.append(f"Areas: {', '.join(store.agents)}\n")
    parts.append(f"# Chat excerpt\n\n{digest}\n")
    return "\n".join(parts)


def ask_model(prompt, model):
    claude = shutil.which("claude")
    if not claude:
        raise RuntimeError("claude CLI not found on PATH")
    result = subprocess.run(
        [claude, "-p", "--model", model, "--output-format", "json",
         "--tools", "", "--no-session-persistence", "--disable-slash-commands"],
        input=prompt, capture_output=True, encoding="utf-8",
        timeout=CLAUDE_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise RuntimeError(f"claude exited with {result.returncode}: {result.stderr or result.stdout}")
    return json.loads(result.stdout)["result"]


def parse_ops(answer):
    start, end = answer.find("{"), answer.rfind("}")
    if start < 0 or end < 0:
        raise ValueError(f"no JSON in answer: {answer[:200]}")
    return json.loads(answer[start:end + 1])["ops"]


def apply_ops(store, ops):
    """Apply the operations. Returns False if any of them hit a hash conflict."""
    clean = True
    for op in ops:
        try:
            if op["op"] == "delete":
                store.delete(op["file"], op["base_hash"], "curator", op.get("summary", ""))
            else:
                store.write(op["file"], op["content"], op["base_hash"], "curator", op.get("summary", ""))
            log(store, f"{op['op']} {op['file']}: {op.get('summary', '')}")
        except Conflict as conflict:
            log(store, f"conflict, retrying next cycle: {conflict}")
            clean = False
        except ValueError as error:
            log(store, f"rejected: {error}")
    return clean


def cycle(store, config, ask=ask_model):
    cursors = load_cursors(store)
    digest, new_cursors, budget_reached = collect(store, cursors, config["max_digest_chars"])
    if digest is None:
        # Agent-only output waits for the person's next message and costs no model call.
        # A window full of it moves on, or a later message would never come into reach.
        if budget_reached:
            save_cursors(store, new_cursors)
        log(store, "no new input from the person")
        return
    ops = parse_ops(ask(build_prompt(store, digest), config["model"]))
    if not ops:
        log(store, "nothing worth keeping")
    if apply_ops(store, ops):
        save_cursors(store, new_cursors)


def run(once=False, interval=None):
    store = Store()
    config = load_config(store.root)["curator"]
    wait = interval or config["interval_seconds"]
    while True:
        try:
            cycle(store, config)
        except Exception as error:  # noqa: BLE001 - the watcher has to survive a bad cycle
            log(store, f"cycle failed, chat position kept: {error}")
            if once:
                return 1
        if once:
            return 0
        time.sleep(wait)

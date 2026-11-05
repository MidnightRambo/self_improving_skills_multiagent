"""Connects a project folder to the hive, using only local, untracked Claude Code files."""
import json
import sys
from pathlib import Path

from .store import Store

BLOCK_START = "<!-- hive:start -->"
BLOCK_END = "<!-- hive:end -->"

BLOCK = """{start}
# Shared knowledge (hive)

You are the **{agent}** agent. Other agents work on the same product in parallel, and all of you share a knowledge base. It is loaded at session start, and changes by others arrive automatically during the session.

Save knowledge yourself as soon as you have it, without being asked. The person's first message usually describes the product and your role: save that before you start working. After that, save whenever the person corrects you, adds something they forgot to mention, or states a requirement.

One message often mixes levels, so sort each statement on its own. The test is whether the other agents would do anything differently if they knew it:

- `shared/product.md`: what the product is and who it is for
- `shared/requirements.md`: requirements for the whole solution, such as testing, code quality, performance or where it has to run. A requirement that names no area applies to all of them, even if only you were told.
- `shared/interfaces.md`: what connects the areas, such as API contracts and data formats
- `{agent}/<topic>.md`: what only concerns your area, such as your language, frameworks, libraries and tooling. How you implement a shared requirement also belongs here.

Other topics get their own file on the matching level. `# Title` as first line, short bullet points. Extend a fitting file rather than creating a new one, and leave out task progress.

Knowledge files change only through this command, never through Edit or Write:

```
{kb} read shared/topic.md
{kb} write shared/topic.md --expect <hash> --summary "one line" --append "- new point"
{kb} write shared/topic.md --expect <hash> --summary "one line" --from <file with the full new content>
{kb} list
```

`read` prints the hash, and a file that does not exist yet has the hash `new`. Pass the hash from your last read to `--expect`. Multi-line text goes into `--append` as one quoted argument with real line breaks, and a new file starts with its `# Title` line. Keep each call a single plain command, since pipes, `<(...)` and `&&` need a permission prompt. If `write` exits with code 3, someone else changed the file: nothing was written, and the output shows the current content and hash. Merge your change into that content and write again with the new hash.
{end}
"""


def kb_command(hive_script):
    python = Path(sys.executable).as_posix()
    script = Path(hive_script).as_posix()
    quoted = [f'"{p}"' if " " in p else p for p in (python, script)]
    return " ".join(quoted) + " kb"


def hook_entry(hive_script, event, agent):
    return {
        "type": "command",
        "command": sys.executable,
        "args": [str(hive_script), "hook", event, "--agent", agent],
        "timeout": 15,
    }


def is_hive_group(group):
    return any("hive.py" in " ".join(h.get("args", [])) for h in group.get("hooks", []))


def merge_settings(settings, hive_script, agent):
    hooks = settings.setdefault("hooks", {})
    wanted = {
        "SessionStart": ("session-start", None),
        "UserPromptSubmit": ("prompt", None),
        "PostToolUse": ("post-tool", "*"),
        "PreToolUse": ("pre-tool", "Edit|Write|MultiEdit|NotebookEdit"),
    }
    for event, (name, matcher) in wanted.items():
        groups = [g for g in hooks.get(event, []) if not is_hive_group(g)]
        group = {"hooks": [hook_entry(hive_script, name, agent)]}
        if matcher:
            group["matcher"] = matcher
        hooks[event] = groups + [group]
    settings.setdefault("env", {})["HIVE_AGENT"] = agent
    kb = kb_command(hive_script)
    allow = settings.setdefault("permissions", {}).setdefault("allow", [])
    for rule in (f"Bash({kb} *)", f"PowerShell({kb} *)"):
        if rule not in allow:
            allow.append(rule)
    return settings


def merge_block(existing, block):
    if BLOCK_START in existing and BLOCK_END in existing:
        before = existing.split(BLOCK_START)[0]
        after = existing.split(BLOCK_END, 1)[1].lstrip("\n")
        return before + block + after
    return (existing.rstrip() + "\n\n" if existing.strip() else "") + block


def attach(agent, project):
    store = Store()
    if agent not in store.agents:
        raise SystemExit(f"unknown agent {agent!r}, configured: {', '.join(store.agents)}")
    project = Path(project).resolve()
    if not project.is_dir():
        raise SystemExit(f"folder does not exist: {project}")
    hive_script = store.root / "hive.py"

    settings_path = project / ".claude" / "settings.local.json"
    settings_path.parent.mkdir(exist_ok=True)
    settings = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.exists() else {}
    merged = merge_settings(settings, hive_script, agent)
    settings_path.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")

    memo_path = project / "CLAUDE.local.md"
    existing = memo_path.read_text(encoding="utf-8") if memo_path.exists() else ""
    block = BLOCK.format(start=BLOCK_START, end=BLOCK_END, agent=agent, kb=kb_command(hive_script))
    memo_path.write_text(merge_block(existing, block), encoding="utf-8")
    print(f"attached {agent}: {project}")
    print(f"  {settings_path}\n  {memo_path}")
    print("Start claude in that folder (running sessions need a restart).")
    return 0

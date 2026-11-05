#!/usr/bin/env python
"""Hive: shared, self-maintaining knowledge for parallel Claude Code sessions."""
import argparse
import os
import sys
from pathlib import Path

from hivelib import attach, curator, hooks
from hivelib.store import Conflict, Store, title_of

EXIT_CONFLICT = 3


def kb_read(store, args):
    text, digest = store.read(args.file)
    print(f"hash: {digest}")
    if text:
        print(text, end="" if text.endswith("\n") else "\n")
    return 0


def new_content(store, args):
    if args.append is not None:
        current = store.read(args.file)[0]
        separator = "" if not current or current.endswith("\n") else "\n"
        return f"{current}{separator}{args.append}\n"
    if args.source:
        return Path(args.source).read_text(encoding="utf-8")
    return sys.stdin.buffer.read().decode("utf-8")


def kb_write(store, args):
    agent = os.environ.get("HIVE_AGENT", "unknown")
    try:
        digest = store.write(args.file, new_content(store, args), args.expect, agent, args.summary)
    except Conflict as conflict:
        print(f"CONFLICT: {args.file} changed, nothing was written.")
        print(f"Your hash: {conflict.expected}. Current state:")
        kb_read(store, args)
        return EXIT_CONFLICT
    print(f"written, hash: {digest}")
    return 0


def kb_rm(store, args):
    try:
        store.delete(args.file, args.expect, os.environ.get("HIVE_AGENT", "unknown"), args.summary)
    except Conflict as conflict:
        print(f"CONFLICT: {args.file} has hash {conflict.actual}, nothing was deleted.")
        return EXIT_CONFLICT
    print("deleted")
    return 0


def kb_list(store, args):
    for file in store.files():
        text, digest = store.read(file)
        print(f"{digest}  {file}  {title_of(text, '')}")
    return 0


def kb_log(store, args):
    for entry in store.entries()[-args.last:]:
        print(f"{entry['seq']:>4} {entry['ts']} {entry['agent']:<10} {entry['file']}: {entry['summary']}")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    kb = commands.add_parser("kb", help="read and write knowledge").add_subparsers(dest="kb", required=True)
    read = kb.add_parser("read")
    read.add_argument("file")
    read.set_defaults(run=kb_read)
    write = kb.add_parser("write", help="content comes from --append, --from or stdin")
    write.add_argument("file")
    write.add_argument("--expect", required=True, help="hash from the last read, or 'new'")
    write.add_argument("--summary", default="")
    write.add_argument("--append", help="add this text at the end of the file")
    write.add_argument("--from", dest="source", help="file holding the complete new content")
    write.set_defaults(run=kb_write)
    remove = kb.add_parser("rm")
    remove.add_argument("file")
    remove.add_argument("--expect", required=True)
    remove.add_argument("--summary", default="")
    remove.set_defaults(run=kb_rm)
    kb.add_parser("list").set_defaults(run=kb_list)
    history = kb.add_parser("log")
    history.add_argument("--last", type=int, default=20)
    history.set_defaults(run=kb_log)

    connect = commands.add_parser("attach", help="connect a project folder to an agent")
    connect.add_argument("agent")
    connect.add_argument("project")

    watch = commands.add_parser("curate", help="run the third agent")
    watch.add_argument("--once", action="store_true")
    watch.add_argument("--interval", type=int, help="seconds between cycles")

    hook = commands.add_parser("hook", help="called by Claude Code")
    hook.add_argument("event", choices=["session-start", "prompt", "post-tool", "pre-tool"])
    hook.add_argument("--agent", required=True)
    return parser


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    args = build_parser().parse_args()
    if args.command == "hook":
        return hooks.run(args.event, args.agent)
    if args.command == "attach":
        return attach.attach(args.agent, args.project)
    if args.command == "curate":
        return curator.run(once=args.once, interval=args.interval)
    try:
        return args.run(Store(), args)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

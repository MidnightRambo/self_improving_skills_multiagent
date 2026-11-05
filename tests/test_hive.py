import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hivelib import attach, curator, hooks, transcript  # noqa: E402
from hivelib.store import Conflict, MISSING, Store  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        shutil.copy(ROOT / "hive.config.json", self.dir)
        shutil.copytree(ROOT / "prompts", self.dir / "prompts")
        self.store = Store(self.dir)

    def kb(self, *args, agent="frontend"):
        env = {**os.environ, "HIVE_ROOT": str(self.dir), "HIVE_AGENT": agent}
        return subprocess.run([sys.executable, str(ROOT / "hive.py"), "kb", *args],
                              capture_output=True, encoding="utf-8", env=env)


class StoreTests(Base):
    def test_stale_hash_is_refused_and_keeps_the_other_write(self):
        first = self.store.write("shared/a.md", "one\n", MISSING, "frontend")
        self.store.write("shared/a.md", "two\n", first, "backend")
        with self.assertRaises(Conflict):
            self.store.write("shared/a.md", "three\n", first, "frontend")
        self.assertEqual(self.store.read("shared/a.md")[0], "two\n")

    def test_creating_a_file_twice_conflicts(self):
        self.store.write("shared/a.md", "one", MISSING, "frontend")
        with self.assertRaises(Conflict):
            self.store.write("shared/a.md", "two", MISSING, "backend")

    def test_paths_outside_the_knowledge_base_are_rejected(self):
        for bad in ("../x.md", "shared/../../x.md", "shared/a.txt", "a.md", "other/a.md", "C:/x/a.md"):
            with self.assertRaises(ValueError, msg=bad):
                self.store.write(bad, "x", MISSING, "frontend")

    def test_no_update_is_lost_when_processes_race(self):
        """Every process loops read, write, retry on conflict: all lines must survive."""
        self.store.write("shared/race.md", "start\n", MISSING, "setup")
        script = (
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "from hivelib.store import Store, Conflict\n"
            "s = Store(sys.argv[2])\n"
            "for i in range(10):\n"
            "    while True:\n"
            "        text, h = s.read('shared/race.md')\n"
            "        try:\n"
            "            s.write('shared/race.md', text + f'{sys.argv[3]}-{i}\\n', h, sys.argv[3]); break\n"
            "        except Conflict: pass\n"
        )

        def worker(n):
            return subprocess.run([sys.executable, "-c", script, str(ROOT), str(self.dir), f"w{n}"],
                                  capture_output=True, encoding="utf-8")

        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(worker, range(6)))
        for result in results:
            self.assertEqual(result.returncode, 0, result.stderr)
        lines = self.store.read("shared/race.md")[0].splitlines()
        self.assertEqual(len(lines), 61)
        self.assertEqual(len(set(lines)), 61)
        self.assertEqual([e["seq"] for e in self.store.entries()], list(range(1, 62)))


class CliTests(Base):
    def test_conflict_exits_3_and_shows_current_state(self):
        self.assertEqual(self.kb("write", "shared/a.md", "--expect", "new", "--append", "- ä").returncode, 0)
        result = self.kb("write", "shared/a.md", "--expect", "stale", "--append", "- b")
        self.assertEqual(result.returncode, 3)
        self.assertIn("- ä", result.stdout)
        self.assertEqual(self.store.read("shared/a.md")[0], "- ä\n")

    def test_read_of_a_missing_file_reports_new(self):
        self.assertIn("hash: new", self.kb("read", "shared/none.md").stdout)


class HookTests(Base):
    def test_frontend_requirement_reaches_backend_once(self):
        session = hooks.load_session(self.store, {"session_id": "s1"}, "backend")
        self.store.write("shared/perf.md", "- fast\n", MISSING, "frontend", "performance")
        text, seen = hooks.updates(self.store, "backend", session["seen_seq"])
        self.assertIn("- fast", text)
        self.assertIsNone(hooks.updates(self.store, "backend", seen)[0])

    def test_own_changes_and_foreign_areas_are_not_delivered(self):
        self.store.write("shared/a.md", "x", MISSING, "backend")
        self.store.write("frontend/b.md", "y", MISSING, "curator")
        text, seen = hooks.updates(self.store, "backend", 0)
        self.assertIsNone(text)
        self.assertEqual(seen, 2)

    def test_update_text_stays_within_the_cap(self):
        for i in range(8):
            self.store.write(f"shared/f{i}.md", "line\n" * 800, MISSING, "curator", f"topic {i}")
        text, _ = hooks.updates(self.store, "backend", 0)
        self.assertLess(len(text), 10000)
        self.assertIn("shared/f7.md", text)

    def test_snapshot_lists_what_does_not_fit(self):
        self.store.write("shared/big.md", "# Big\n" + "x" * 20000, MISSING, "curator")
        text = hooks.snapshot(self.store, "backend")
        self.assertLess(len(text), 10000)
        self.assertIn("shared/big.md: Big", text)

    def pre_tool_output(self, target):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            hooks.on_pre_tool(self.store, {"tool_name": "Edit", "tool_input": {"file_path": str(target)}})
        return out.getvalue()

    def test_direct_edit_of_knowledge_is_denied(self):
        self.assertIn("deny", self.pre_tool_output(self.store.knowledge / "shared" / "a.md"))
        self.assertEqual(self.pre_tool_output(self.dir / "src.py"), "")


def record(kind, content, **extra):
    return json.dumps({"type": kind, "message": {"content": content}, **extra}) + "\n"


def agent_text(text):
    return record("assistant", [{"type": "text", "text": text}])


class TranscriptTests(Base):
    def write(self, text):
        path = self.dir / "t.jsonl"
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def test_keeps_chat_and_drops_tool_noise(self):
        path = self.write(
            record("user", "needs to be fast")
            + record("user", [{"type": "tool_result", "content": "secret output"}])
            + record("assistant", [{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": "ok"}])
            + record("user", "meta", isMeta=True)
            + record("user", "side", isSidechain=True)
            + record("user", "<command-name>/clear</command-name>")
            + json.dumps({"type": "attachment"}) + "\n"
        )
        messages, _, _ = transcript.read_since(path, 0, 1000)
        self.assertEqual(messages, [("user", "needs to be fast"), ("assistant", "ok")])

    def test_half_written_line_waits_for_the_next_read(self):
        complete = record("user", "one")
        path = self.write(complete + '{"type": "us')
        messages, offset, _ = transcript.read_since(path, 0, 1000)
        self.assertEqual(len(messages), 1)
        self.assertEqual(offset, len(complete))

    def test_budget_stops_reading_without_losing_messages(self):
        path = self.write(record("user", "a" * 100) + record("user", "b" * 100))
        first, offset, reached = transcript.read_since(path, 0, 150)
        second, _, _ = transcript.read_since(path, offset, 150)
        self.assertTrue(reached)
        self.assertEqual([len(first), len(second)], [1, 1])


class CuratorTests(Base):
    config = {"max_digest_chars": 10000, "model": "test"}

    def register(self, agent, lines):
        path = self.dir / f"{agent}.jsonl"
        path.write_text(lines, encoding="utf-8", newline="\n")
        hooks.save_session(self.store, {"session_id": agent},
                           {"agent": agent, "seen_seq": 0, "transcript_path": str(path)})

    def test_requirement_flows_from_chat_into_shared_knowledge(self):
        self.register("frontend", record("user", "must be tuned for performance"))
        prompts = []

        def ask(prompt, model):
            prompts.append(prompt)
            return json.dumps({"ops": [{"op": "upsert", "file": "shared/perf.md", "base_hash": "new",
                                        "content": "# Perf\n- fast\n", "summary": "perf"}]})

        curator.cycle(self.store, self.config, ask)
        self.assertIn("must be tuned for performance", prompts[0])
        self.assertIn("- fast", self.store.read("shared/perf.md")[0])
        curator.cycle(self.store, self.config, ask)
        self.assertEqual(len(prompts), 1, "the same chat must not be processed twice")

    def test_agent_only_output_costs_no_model_call(self):
        self.register("backend", agent_text("working"))
        curator.cycle(self.store, self.config, lambda *_: self.fail("model was called"))

    def test_person_is_reached_behind_a_long_agent_monologue(self):
        self.register("backend", agent_text("x" * 1400) * 20 + record("user", "behind the wall"))
        config = {**self.config, "max_digest_chars": 5000}
        prompts = []

        def ask(prompt, model):
            prompts.append(prompt)
            return '{"ops": []}'

        for _ in range(8):
            curator.cycle(self.store, config, ask)
        self.assertTrue(any("behind the wall" in p for p in prompts))

    def test_conflict_keeps_the_chat_position_for_a_retry(self):
        self.register("frontend", record("user", "remember this"))
        self.store.write("shared/a.md", "theirs", MISSING, "backend")
        stale = json.dumps({"ops": [{"op": "upsert", "file": "shared/a.md", "base_hash": "stale", "content": "x"}]})
        curator.cycle(self.store, self.config, lambda *_: stale)
        self.assertEqual(self.store.read("shared/a.md")[0], "theirs")
        self.assertEqual(curator.load_cursors(self.store), {})

    def test_failed_model_call_keeps_the_chat_position(self):
        self.register("frontend", record("user", "remember this"))
        with self.assertRaises(ValueError):
            curator.cycle(self.store, self.config, lambda *_: "sorry, no json")
        self.assertEqual(curator.load_cursors(self.store), {})


class AttachTests(unittest.TestCase):
    def test_merge_keeps_foreign_settings_and_is_repeatable(self):
        foreign = {"matcher": "Bash", "hooks": [{"type": "command", "command": "x"}]}
        settings = {"hooks": {"PreToolUse": [foreign]}, "theme": "dark"}
        for _ in range(2):
            settings = attach.merge_settings(settings, ROOT / "hive.py", "frontend")
        self.assertEqual(settings["theme"], "dark")
        self.assertEqual(len(settings["hooks"]["PreToolUse"]), 2)
        self.assertEqual(settings["hooks"]["PreToolUse"][0], foreign)
        self.assertEqual(len(settings["permissions"]["allow"]), 2)

    def test_block_is_replaced_and_foreign_text_stays(self):
        first = attach.merge_block("my notes\n", f"{attach.BLOCK_START}\nold\n{attach.BLOCK_END}\n")
        second = attach.merge_block(first, f"{attach.BLOCK_START}\nnew\n{attach.BLOCK_END}\n")
        self.assertIn("my notes", second)
        self.assertIn("new", second)
        self.assertNotIn("old", second)


if __name__ == "__main__":
    unittest.main()

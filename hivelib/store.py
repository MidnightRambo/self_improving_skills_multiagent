"""Knowledge store: hash-checked writes, a short OS lock, and a change log."""
import contextlib
import difflib
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path

MISSING = "new"  # the "hash" of a file that does not exist yet
LOCK_TIMEOUT_SECONDS = 10
WINDOWS_RETRIES = 50  # Windows refuses access to a file while it is being replaced


class Conflict(Exception):
    """The file changed since the caller read it."""

    def __init__(self, file, expected, actual):
        super().__init__(f"{file}: expected {expected}, found {actual}")
        self.file, self.expected, self.actual = file, expected, actual


def default_root():
    return Path(os.environ.get("HIVE_ROOT") or Path(__file__).resolve().parent.parent)


def hash_bytes(data):
    return hashlib.sha256(data).hexdigest()[:16]


def load_config(root):
    return json.loads((Path(root) / "hive.config.json").read_text(encoding="utf-8"))


@contextlib.contextmanager
def file_lock(path, timeout=LOCK_TIMEOUT_SECONDS):
    """Exclusive lock held by the OS, so a crashed process cannot leave it stuck."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                _lock(handle)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"could not lock {path}")
                time.sleep(0.02)
        try:
            yield
        finally:
            _unlock(handle)
    finally:
        handle.close()


if os.name == "nt":
    import msvcrt

    def _lock(handle):
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(handle):
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock(handle):
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle):
        fcntl.flock(handle, fcntl.LOCK_UN)


def _with_retries(action):
    for attempt in range(WINDOWS_RETRIES):
        try:
            return action()
        except PermissionError:
            if attempt == WINDOWS_RETRIES - 1:
                raise
            time.sleep(0.02)


class Store:
    def __init__(self, root=None):
        self.root = Path(root or default_root())
        self.knowledge = self.root / "knowledge"
        self.state = self.root / ".hive"
        self.changelog = self.state / "changelog.jsonl"
        self.lock_path = self.state / "store.lock"
        self.agents = load_config(self.root)["agents"]

    def resolve(self, file):
        """Map a relative name such as shared/api.md to a path, rejecting anything else."""
        parts = Path(str(file).replace("\\", "/")).parts
        if (
            len(parts) < 2
            or ".." in parts
            or parts[0] not in ["shared", *self.agents]
            or not parts[-1].endswith(".md")
        ):
            scopes = ", ".join(["shared", *self.agents])
            raise ValueError(f"invalid file {file!r}: use <scope>/<name>.md with scope in: {scopes}")
        return self.knowledge.joinpath(*parts)

    def read(self, file):
        """Return (text, hash). A missing file is ("", MISSING)."""
        path = self.resolve(file)
        try:
            data = _with_retries(path.read_bytes)
        except FileNotFoundError:
            return "", MISSING
        return data.decode("utf-8"), hash_bytes(data)

    def write(self, file, content, expected, agent, summary=""):
        """Replace the file only if it still has the expected hash. Returns the new hash."""
        path = self.resolve(file)
        data = content.encode("utf-8")
        with file_lock(self.lock_path):
            old_text, actual = self.read(file)
            if actual != expected:
                raise Conflict(file, expected, actual)
            new_hash = hash_bytes(data)
            if new_hash == actual:
                return actual
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
            with os.fdopen(fd, "wb") as out:
                out.write(data)
            _with_retries(lambda: os.replace(tmp, path))
            self._log(file, agent, summary, actual, new_hash, _added_lines(old_text, content))
        return new_hash

    def delete(self, file, expected, agent, summary=""):
        path = self.resolve(file)
        with file_lock(self.lock_path):
            _, actual = self.read(file)
            if actual != expected:
                raise Conflict(file, expected, actual)
            if actual != MISSING:
                _with_retries(path.unlink)
                self._log(file, agent, summary, actual, MISSING, "")

    def _log(self, file, agent, summary, old, new, added):
        entry = {
            "seq": self.latest_seq() + 1,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "agent": agent,
            "file": str(file).replace("\\", "/"),
            "summary": summary,
            "old": old,
            "new": new,
            "added": added,
        }
        self.state.mkdir(parents=True, exist_ok=True)
        with open(self.changelog, "a", encoding="utf-8", newline="\n") as log:
            log.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def entries(self, after=0):
        try:
            data = _with_retries(self.changelog.read_bytes)
        except FileNotFoundError:
            return []
        found = []
        for line in data.decode("utf-8", errors="replace").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:  # a line still being appended
                continue
            if entry["seq"] > after:
                found.append(entry)
        return found

    def latest_seq(self):
        entries = self.entries()
        return entries[-1]["seq"] if entries else 0

    def files(self, agent=None):
        """All knowledge files as relative names, limited to what an agent gets to see."""
        names = sorted(
            p.relative_to(self.knowledge).as_posix() for p in self.knowledge.rglob("*.md")
        )
        return [n for n in names if agent is None or visible_to(agent, n)]


def visible_to(agent, file):
    return file.split("/")[0] in ("shared", agent)


def title_of(text, fallback):
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def _added_lines(old, new):
    diff = difflib.ndiff(old.splitlines(), new.splitlines())
    return "\n".join(line[2:] for line in diff if line.startswith("+ "))

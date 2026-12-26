"""Atomic, revision-checked JSON files for local configuration."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class ConfigurationConflict(Exception):
    """The file changed since it was read."""


def _revision(data: bytes | None) -> str:
    return hashlib.sha256(data).hexdigest() if data is not None else "missing"


@contextmanager
def _file_lock(path: Path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + 10
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Configuration lock timed out")
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
        yield
    finally:
        if locked:
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


class RevisionedJsonFile:
    """A single local JSON file with atomic writes and optimistic concurrency."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def revision(self) -> str:
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            data = None
        return _revision(data)

    def read(self, default: Any) -> tuple[Any, str]:
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            data = None
        return (json.loads(data) if data is not None else default), _revision(data)

    def write(self, payload: Any, expected_revision: str) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with _file_lock(Path(str(self.path) + ".lock")):
            try:
                current = self.path.read_bytes()
            except FileNotFoundError:
                current = None
            if _revision(current) != expected_revision:
                raise ConfigurationConflict("Configuration changed in another session; reload and retry")
            data = json.dumps(payload, indent=2).encode("utf-8")
            fd, temporary = tempfile.mkstemp(prefix=self.path.stem + "-", suffix=".tmp",
                                               dir=self.path.parent)
            try:
                if os.name == "posix":
                    os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        return _revision(data)

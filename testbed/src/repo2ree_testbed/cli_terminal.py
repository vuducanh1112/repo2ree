from __future__ import annotations

import errno
import fcntl
import json
import os
import pty
import re
import select
import shlex
import struct
import subprocess
import termios
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final
from uuid import uuid4

from repo2ree_testbed.cli_cast import Header
from repo2ree_testbed.cli_machine import Machine
from repo2ree_testbed.cli_session import LOG_LINES
from repo2ree_testbed.exercise_cli import Answer
from repo2ree_testbed.stack.environments import ENVIRONMENTS, machine_exec

COLUMNS: Final = 110
ROWS: Final = 32
TERM: Final = "xterm-256color"
STEP_SECONDS: Final = 3600
ATTACH_SECONDS: Final = 60
PLUMBING: Final = frozenset({"--run-id", "--context"})
QUESTION: Final = re.compile(r"\[y/N\]: *$")
ESCAPES: Final = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\r")


class TerminalError(RuntimeError):
    pass


def typed_words(words: Sequence[str]) -> list[str]:
    typed: list[str] = []
    skip = False
    for word in words:
        if skip:
            skip = False
        elif word in PLUMBING:
            skip = True
        elif word != "--json":
            typed.append(word)
    return typed


def plain(text: str) -> str:
    return ESCAPES.sub("", text)


def _attached(primary: int) -> None:
    waited = time.monotonic() + ATTACH_SECONDS
    while termios.tcgetattr(primary)[3] & termios.ICANON:
        if time.monotonic() > waited:
            raise TerminalError(f"nothing took the terminal over in {ATTACH_SECONDS} s to type into")
        time.sleep(0.05)


def _type(primary: int, typing: bytes) -> None:
    _attached(primary)
    for line in typing.splitlines(keepends=True):
        os.write(primary, line)
    os.write(primary, b"\x04" if typing.endswith(b"\n") or not typing else b"\x04\x04")


def _sized(descriptor: int) -> None:
    fcntl.ioctl(descriptor, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLUMNS, 0, 0))


@dataclass
class Terminal:
    machines: Sequence[Machine]
    cast: Path
    events: list[tuple[float, str]] = field(default_factory=list)
    started: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        header = Header(width=COLUMNS, height=ROWS, timestamp=int(self.started), title=self.cast.parent.parent.name)
        self.cast.parent.mkdir(parents=True, exist_ok=True)
        self.cast.write_text(header.model_dump_json() + "\n", encoding="utf-8")

    def _machine(self, root: Path) -> Machine:
        for machine in self.machines:
            if root.is_relative_to(machine.workdir):
                return machine
        raise TerminalError(f"no machine of this test holds {root}")

    def _show(self, text: str, at: float | None = None) -> None:
        elapsed = round((at if at is not None else time.time()) - self.started, 6)
        with self.cast.open("a", encoding="utf-8") as cast:
            cast.write(json.dumps([elapsed, "o", text]) + "\n")

    def _prompt(self, where: str, typed: Sequence[str]) -> None:
        self._show(f"\x1b[36m{where}\x1b[0m \x1b[1m$\x1b[0m {shlex.join(typed)}\r\n")

    def _session(self, command: list[str], typing: bytes | None) -> tuple[int, str]:
        primary, secondary = pty.openpty()
        _sized(secondary)
        process = subprocess.Popen(command, stdin=secondary, stdout=secondary, stderr=secondary, start_new_session=True)
        os.close(secondary)
        typist = threading.Thread(target=_type, args=(primary, typing), daemon=True) if typing is not None else None
        if typist is not None:
            typist.start()
        shown: list[str] = []
        deadline = time.time() + STEP_SECONDS
        while time.time() < deadline:
            ready, _, _ = select.select([primary], [], [], 1.0)
            if not ready:
                if process.poll() is not None:
                    break
                continue
            try:
                chunk = os.read(primary, 1 << 16)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break
            if not chunk:
                break
            text = chunk.decode(errors="replace")
            shown.append(text)
            self._show(text)
            if QUESTION.search(plain(text)):
                os.write(primary, b"y\r")
        else:
            process.kill()
        if typist is not None:
            typist.join(timeout=10)
        os.close(primary)
        return process.wait(timeout=60), "".join(shown)

    def run(
        self, root: Path, words: Sequence[str], stdin: bytes | None, variables: Mapping[str, str] | None = None
    ) -> Answer:
        if stdin:
            raise TerminalError("a command typed in the terminal reads nothing on stdin")
        machine = self._machine(root)
        result = machine.workdir / ".terminal" / f"{uuid4().hex}.json"
        result.parent.mkdir(parents=True, exist_ok=True)
        plumbing = [word for word in words if word != "--json"]
        self._prompt(root.name, ["ree", *typed_words(words)])
        environment = {"TERM": TERM, "COLUMNS": str(COLUMNS), **dict(variables or {})}
        command = machine_exec(
            ENVIRONMENTS[machine.environment],
            machine.container,
            ["ree", "-C", str(root), "--result-file", str(result), *plumbing],
            environment,
            terminal=True,
        )
        status, shown = self._session(command, None)
        answered = result.read_bytes() if result.is_file() else b""
        result.unlink(missing_ok=True)
        log = "\n".join(plain(shown).splitlines()[-LOG_LINES:])
        return Answer(status, answered, log)

    def edit(self, root: Path, path: str, content: str | None) -> None:
        machine = self._machine(root)
        where = f"overlay/{path}"
        typed = ["rm", where] if content is None else ["cat", ">", where]
        self._prompt(root.name, typed)
        shell = (
            f"rm -- {shlex.quote(where)}"
            if content is None
            else f'mkdir -p -- "$(dirname {shlex.quote(where)})" && cat > {shlex.quote(where)}'
        )
        command = machine_exec(
            ENVIRONMENTS[machine.environment],
            machine.container,
            ["sh", "-c", shell],
            {"TERM": TERM},
            root,
            terminal=True,
        )
        status, _ = self._session(command, None if content is None else content.encode())
        target = root / "overlay" / path
        if status != 0:
            raise TerminalError(f"{shlex.join(typed)} in {root} exited {status}")
        if content is not None and target.read_text(encoding="utf-8") != content:
            raise TerminalError(f"{where} in {root} does not hold what was typed into it")

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, TypeAdapter, ValidationError

from repo2ree_core.execution.tools import TOOLS_DIR, picked
from repo2ree_ree.capture import NotCaptured, RunCaptures
from repo2ree_ree.tracing import (
    AccessedFile,
    ExecutedProgram,
    FileAccess,
    FileAccessKind,
    FileAccessListing,
    NetworkAccess,
    NetworkCall,
    NetworkEndpoint,
    NetworkFamily,
    NetworkOutcome,
    NetworkUse,
    ProcessesStarted,
    TracedComparison,
    network_key,
)

RECORD_PREFIX = ".workspace-trace-"
LISTED = 500
PROCESS_CALLS = ("execve", "execveat", "clone", "clone3", "?fork", "?vfork")
NETWORK_CALLS = ("connect", "bind", "sendto")
FILE_CALLS = (
    "openat",
    "?open",
    "?creat",
    "?rename",
    "renameat",
    "renameat2",
    "?unlink",
    "unlinkat",
    "?mkdir",
    "mkdirat",
    "truncate",
)
PROBE = "-f --seccomp-bpf -qq -o /dev/null -e trace=connect true"
RECORDER = picked("ree-file-access-recorder")

TRACER = rf"""
r=$0; t=$1; f=$2; shift 2; s={picked("strace")}
if ! ( : > "$r" && : > "$r.stderr" ) 2>/dev/null; then exec "$@"; fi
if [ ! -x "$s" ]; then
  {{ printf 'strace is not available for %s where the script ran\n' "$(uname -m)" > "$r.unavailable"; }} 2>/dev/null
  exec "$@"; fi
p=$("$s" {PROBE} 2>&1) && [ -z "$p" ] || {{
  {{ printf '%s\n' "${{p:-the trial trace failed}}" > "$r.unavailable"; }} 2>/dev/null; exec "$@"; }}
if [ -n "$f" ]; then
  if [ -x {RECORDER} ] && {RECORDER} --probe 2>/dev/null && : > "$r.recorder"; then :; else t="$t,$f"; fi
fi
exec 3>&2
exec "$s" -f --seccomp-bpf -qq -e signal=none -s 256 -o "$r" -e "trace=$t" \
  -- sh -c 'exec 2>&3 3>&-; exec "$@"' sh "$@" 2>>"$r.stderr"
"""

RECORDING = rf"""
r=$0
if [ -e "$r.recorder" ]; then exec {RECORDER} --output "$r.files" -- "$@"; fi
exec "$@"
"""

_LINE = re.compile(r"^(\d+)\s+(.*)$")
_RESUMED = re.compile(r"^<\.\.\. (\w+) resumed>(.*)$")
_CALL = re.compile(r"^(\w+)\((.*)\)\s+=\s+(-?\d+|\?|0x[0-9a-f]+)(.*)$", re.DOTALL)
_STRING = r'"((?:[^"\\]|\\.)*)"'
_FIRST_STRING = re.compile(_STRING)
_ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{2}|[0-7]{1,3}|.)")
_SIMPLE = {"n": "\n", "t": "\t", "r": "\r", "v": "\v", "f": "\f", '"': '"', "\\": "\\"}
_ADDRESS = re.compile(r"\{sa_family=(AF_INET6?|AF_UNIX), ([^}]*)\}")
_PORT = re.compile(r"sin6?_port=htons\((\d+)\)")
_INET = re.compile(r'inet_addr\("([^"]*)"\)')
_INET6 = re.compile(r'inet_pton\(AF_INET6, "([^"]*)"')
_UNIX = re.compile(r'sun_path=(@?)"((?:[^"\\]|\\.)*)"')
_WRITE_FLAGS = ("O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "O_APPEND")
_FAMILIES: dict[str, NetworkFamily] = {"AF_INET": "inet", "AF_INET6": "inet6", "AF_UNIX": "unix"}
_DOCKER = (
    "the script did not run where the trace could follow it: the activation or the launch handed it to a process "
    "the trace does not reach, such as a container daemon"
)


@dataclass(frozen=True)
class TraceRecord:
    path: Path

    @property
    def unavailable(self) -> Path:
        return self.path.with_name(f"{self.path.name}.unavailable")

    @property
    def stderr(self) -> Path:
        return self.path.with_name(f"{self.path.name}.stderr")

    @property
    def recorder(self) -> Path:
        return self.path.with_name(f"{self.path.name}.recorder")

    @property
    def files(self) -> Path:
        return self.path.with_name(f"{self.path.name}.files")

    def remove(self) -> None:
        for path in (self.path, self.unavailable, self.stderr, self.recorder, self.files):
            with suppress(OSError):
                path.unlink(missing_ok=True)


def new_record(workspace: Path) -> TraceRecord:
    return TraceRecord(workspace / f"{RECORD_PREFIX}{uuid4().hex}")


def traced_calls(*, network: bool, file_access: bool) -> str:
    calls = (*PROCESS_CALLS, *(NETWORK_CALLS if network else ()), *(FILE_CALLS if file_access else ()))
    return ",".join(calls)


def tracing(record: TraceRecord, calls: str, command: list[str], *, recorded_files: bool = False) -> list[str]:
    files = ",".join(FILE_CALLS) if recorded_files else ""
    return ["sh", "-c", TRACER, record.path.name, calls, files, *command]


def recording_files(record: TraceRecord, command: list[str]) -> list[str]:
    return ["sh", "-c", RECORDING, record.path.name, *command]


def failed(detail: str) -> NotCaptured:
    return NotCaptured(reason="failed", detail=detail)


@dataclass
class _Call:
    index: int
    pid: int
    name: str
    args: str
    result: int | None
    error: str


RecordedCall = Literal[
    "openat",
    "openat2",
    "open",
    "creat",
    "rename",
    "renameat",
    "renameat2",
    "unlink",
    "unlinkat",
    "mkdir",
    "mkdirat",
    "truncate",
]


class _Line(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RecordedAccess(_Line):
    event: Literal["access"]
    call: RecordedCall
    path: str
    to: str | None = None
    flags: NonNegativeInt | None = None
    found: bool | None = None


class RecordedRepeat(_Line):
    event: Literal["repeated"]
    line: NonNegativeInt
    times: PositiveInt


class RecordingRefused(_Line):
    event: Literal["unrecorded"]
    detail: str


RecordedLine = Annotated[RecordedAccess | RecordedRepeat | RecordingRefused, Field(discriminator="event")]
_RECORDED: TypeAdapter[RecordedAccess | RecordedRepeat | RecordingRefused] = TypeAdapter(RecordedLine)
_OPENED_FOR_WRITING = 0o1 | 0o2 | 0o100 | 0o1000 | 0o2000


@dataclass
class Tally:
    started: int = 0
    programs: Counter[str] = field(default_factory=Counter)
    network: Counter[tuple[NetworkCall, NetworkFamily, str, int | None, NetworkOutcome]] = field(
        default_factory=Counter
    )
    files: Counter[tuple[str, FileAccessKind]] = field(default_factory=Counter)
    files_unrecorded: str | None = None


def read_trace(record: TraceRecord, root: tuple[str, ...] | None) -> tuple[Tally | None, str | None]:
    try:
        if record.unavailable.is_file():
            return None, record.unavailable.read_text(errors="replace").strip() or "strace could not trace"
        if not record.path.is_file():
            return None, (
                "the trace was not written: the workspace may not be writable where the script ran, or the activation "
                'or the launch did not hand over with exec "$@"'
            )
        complaint = record.stderr.read_text(errors="replace").strip() if record.stderr.is_file() else ""
        if complaint:
            return None, f"strace reported, so the trace may be incomplete: {complaint.splitlines()[-1]}"
        tally = _tally(record.path, root)
        if tally is not None and record.recorder.is_file():
            tally.files_unrecorded = _recorded_files(record.files, tally)
    except (OSError, ValueError) as exc:
        return None, f"the trace could not be read: {exc}"
    finally:
        record.remove()
    if tally is None:
        return None, _DOCKER
    return tally, None


def _recorded_files(path: Path, tally: Tally) -> str | None:
    if not path.is_file():
        return "the file access recorder wrote no record: the script may have removed it"
    accesses: list[RecordedAccess] = []
    repeats: dict[int, int] = {}
    with path.open(encoding="utf-8", errors="surrogateescape") as lines:
        for number, text in enumerate(lines):
            if not text.endswith("\n"):
                break
            try:
                line = _RECORDED.validate_python(json.loads(text))
            except (ValueError, ValidationError):
                return f"the file access record could not be read at line {number + 1}"
            if isinstance(line, RecordingRefused):
                return f"the file access recorder could not record: {line.detail}"
            if isinstance(line, RecordedRepeat):
                repeats[line.line] = line.times
            else:
                accesses.append(line)
    for number, access in enumerate(accesses):
        if access.found is not False and access.path and access.to != "":
            _count_recorded(access, 1 + repeats.get(number, 0), tally)
    return None


def _count_recorded(access: RecordedAccess, times: int, tally: Tally) -> None:
    call = access.call
    if call in ("openat", "openat2", "open", "creat"):
        written = call == "creat" or bool((access.flags or 0) & _OPENED_FOR_WRITING)
        tally.files[(access.path, "written" if written else "read")] += times
    elif call in ("rename", "renameat", "renameat2"):
        tally.files[(access.path, "renamed_from")] += times
        if access.to is not None:
            tally.files[(access.to, "renamed_to")] += times
    else:
        kind: FileAccessKind = (
            "deleted" if "unlink" in call else "created_directory" if "mkdir" in call else "truncated"
        )
        tally.files[(access.path, kind)] += times


def processes_of(tally: Tally) -> ProcessesStarted:
    programs = sorted(tally.programs.items())
    return ProcessesStarted(
        started=tally.started,
        programs_total=len(programs),
        programs=tuple(ExecutedProgram(program=program, runs=runs) for program, runs in programs[:LISTED]),
    )


def network_of(tally: Tally) -> NetworkAccess:
    uses = sorted(
        (
            NetworkUse(call=call, family=family, address=address, port=port, outcome=outcome, times=times)
            for (call, family, address, port, outcome), times in tally.network.items()
        ),
        key=network_key,
    )
    return NetworkAccess(uses_total=len(uses), uses=tuple(uses[:LISTED]))


def complete_listing(tally: Tally) -> FileAccessListing:
    return FileAccessListing(
        accesses=tuple(
            AccessedFile(file=file, access=access, times=times) for (file, access), times in sorted(tally.files.items())
        ),
        programs=tuple(ExecutedProgram(program=program, runs=runs) for program, runs in sorted(tally.programs.items())),
    )


def file_access_of(tally: Tally) -> FileAccess:
    accesses = sorted(tally.files.items())
    written = {path for path, access in tally.files if access != "read"}
    read = {path for path, access in tally.files if access == "read"} - written
    return FileAccess(
        accesses_total=len(accesses),
        written=len(written),
        read=len(read),
        accesses=tuple(
            AccessedFile(file=file, access=access, times=times) for (file, access), times in accesses[:LISTED]
        ),
    )


def _calls(path: Path) -> Iterator[_Call]:
    pending: dict[int, str] = {}
    with path.open(encoding="utf-8", errors="replace") as lines:
        for index, line in enumerate(lines):
            matched = _LINE.match(line.rstrip("\n"))
            if matched is None:
                continue
            pid, body = int(matched.group(1)), matched.group(2)
            if body.endswith("<unfinished ...>"):
                pending[pid] = body.removesuffix("<unfinished ...>").rstrip()
                continue
            resumed = _RESUMED.match(body)
            if resumed is not None:
                body = pending.pop(pid, f"{resumed.group(1)}(") + resumed.group(2)
            call = _CALL.match(body)
            if call is None:
                continue
            raw = call.group(3)
            result = int(raw) if raw.lstrip("-").isdigit() else 0 if raw.startswith("0x") else None
            yield _Call(index, pid, call.group(1), call.group(2), result, call.group(4).strip())


def _tally(path: Path, root: tuple[str, ...] | None) -> Tally | None:
    children: dict[int, list[tuple[int, int, bool]]] = {}
    start: tuple[int, int] | None = None
    first: int | None = None
    tools: set[int] = set()
    for call in _calls(path):
        first = call.pid if first is None else first
        if call.name in ("clone", "clone3", "fork", "vfork") and call.result is not None and call.result > 0:
            children.setdefault(call.pid, []).append((call.index, call.result, "CLONE_THREAD" in call.args))
        elif call.name in ("execve", "execveat") and call.result == 0 and _is_tool(_strings(call.args)):
            tools.add(call.pid)
        elif (
            start is None
            and root is not None
            and call.name == "execve"
            and call.result == 0
            and tuple(_strings(_argv(call.args))) == root
        ):
            start = (call.pid, call.index)
    if root is None and first is not None:
        start = (first, -1)
    if start is None:
        return None
    root_pid, root_index = start
    included: dict[int, bool] = {root_pid: False}
    waiting = [root_pid]
    while waiting:
        parent = waiting.pop()
        for index, child, thread in children.get(parent, ()):
            if (parent == root_pid and index < root_index) or child in included or child in tools:
                continue
            included[child] = thread
            waiting.append(child)
    tally = Tally(started=sum(1 for thread in included.values() if not thread) - 1)
    for call in _calls(path):
        if call.pid not in included or (call.pid == root_pid and call.index <= root_index):
            continue
        _count(call, tally)
    return tally


def _is_tool(strings: list[str]) -> bool:
    return bool(strings) and f"{TOOLS_DIR}/" in strings[0]


def _count(call: _Call, tally: Tally) -> None:
    name, args, ok = call.name, call.args, call.result is not None and call.result >= 0
    if name in ("execve", "execveat") and ok:
        strings = _strings(args)
        if strings:
            tally.programs[strings[0]] += 1
    elif name in ("connect", "bind", "sendto"):
        _network(call, tally)
    elif not ok:
        return
    elif name in ("openat", "open", "creat"):
        strings = _strings(args)
        if strings:
            written = name == "creat" or any(flag in args.rsplit('"', 1)[-1] for flag in _WRITE_FLAGS)
            tally.files[(strings[0], "written" if written else "read")] += 1
    elif name in ("rename", "renameat", "renameat2"):
        strings = _strings(args)
        if len(strings) >= 2:
            tally.files[(strings[0], "renamed_from")] += 1
            tally.files[(strings[1], "renamed_to")] += 1
    elif name in ("unlink", "unlinkat", "mkdir", "mkdirat", "truncate"):
        strings = _strings(args)
        kind: FileAccessKind = (
            "deleted" if "unlink" in name else "created_directory" if "mkdir" in name else "truncated"
        )
        if strings:
            tally.files[(strings[0], kind)] += 1


def _network(call: _Call, tally: Tally) -> None:
    address = _ADDRESS.search(call.args)
    if address is None:
        return
    family = _FAMILIES[address.group(1)]
    detail = address.group(2)
    port: int | None = None
    if family == "unix":
        unix = _UNIX.search(detail)
        if unix is None:
            return
        where = unix.group(1) + _unescape(unix.group(2))
    else:
        found = (_INET if family == "inet" else _INET6).search(detail)
        port_found = _PORT.search(detail)
        if found is None:
            return
        where, port = found.group(1), int(port_found.group(1)) if port_found else None
    outcome: NetworkOutcome = (
        "succeeded"
        if call.result is not None and call.result >= 0
        else "in_progress"
        if "EINPROGRESS" in call.error
        else "failed"
    )
    name: NetworkCall = "connect" if call.name == "connect" else "bind" if call.name == "bind" else "sendto"
    if where:
        tally.network[(name, family, where, port, outcome)] += 1


def _argv(args: str) -> str:
    opened = args.find("[")
    closed = args.find("]", opened)
    return args[opened + 1 : closed] if opened >= 0 and closed > opened else ""


def _strings(text: str) -> list[str]:
    return [_unescape(found) for found in _FIRST_STRING.findall(text)]


def _unescape(text: str) -> str:
    def one(matched: re.Match[str]) -> str:
        escaped = matched.group(1)
        if escaped[0] == "x":
            return chr(int(escaped[1:], 16))
        if escaped[0].isdigit():
            return chr(int(escaped, 8))
        return _SIMPLE.get(escaped, escaped)

    return _ESCAPE.sub(one, text)


def described_traces(captured: RunCaptures) -> list[str]:
    told: list[str] = []
    if isinstance(captured.processes, ProcessesStarted):
        processes = captured.processes
        told.append(
            f"the script started {processes.started} processes, running {processes.programs_total} distinct programs"
        )
    if isinstance(captured.network, NetworkAccess):
        network = captured.network
        reached = sorted({use.address for use in network.uses if use.family != "unix"})
        local = sorted({use.address for use in network.uses if use.family == "unix"})
        if len(network.uses) == network.uses_total and not reached:
            told.append(
                "the script used no network"
                + (f", only local sockets on this machine ({', '.join(local[:3])})" if local else "")
            )
        else:
            told.append(
                f"the script made {network.uses_total} distinct network calls"
                + (f", to {', '.join(reached[:5])}" + (" and more" if len(reached) > 5 else "") if reached else "")
            )
    if isinstance(captured.file_access, FileAccess):
        files = captured.file_access
        told.append(f"the script changed {files.written} paths and read {files.read} more")
    return told


SHOWN = 8


def described_traced(comparison: TracedComparison | None) -> list[str]:
    if comparison is None:
        return ["processes, network and files (for information): not compared, one side recorded none"]
    told: list[str] = []
    programs, network, files = comparison.programs, comparison.network, comparison.files_changed
    if programs is not None:
        told.append(_difference("programs", "ran", programs.only_author, programs.only_reviewer))
    if network is not None:
        author = tuple(_endpoint(end) for end in network.only_author)
        told.append(_difference("network", "reached", author, tuple(_endpoint(end) for end in network.only_reviewer)))
    if files is not None:
        told.append(_difference("files", "changed", files.only_author, files.only_reviewer))
    return told


def _difference(what: str, verb: str, author: tuple[str, ...], reviewer: tuple[str, ...]) -> str:
    if not author and not reviewer:
        return f"{what} (for information): the same as the author's"
    parts = [
        f"only the {side} run {verb} {_listed(names)}"
        for side, names in (("author's", author), ("reviewer's", reviewer))
        if names
    ]
    return f"{what} (for information): {'; '.join(parts)}"


def _listed(names: tuple[str, ...]) -> str:
    shown = ", ".join(names[:SHOWN])
    return shown + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def _endpoint(endpoint: NetworkEndpoint) -> str:
    port = f":{endpoint.port}" if endpoint.port is not None else ""
    return f"{endpoint.call} {endpoint.address}{port}"

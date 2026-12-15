from __future__ import annotations

import json
import platform
import shutil
import sys
from pathlib import Path

import pytest

from repo2ree_core.evidence.review.comparison import compared_traces_of
from repo2ree_core.execution import tools as tools_module
from repo2ree_core.execution import tracing as tracing_module
from repo2ree_core.execution.capture import CapturePolicy
from repo2ree_core.execution.scripts import ScriptOutcome, ScriptRun, run_script
from repo2ree_core.execution.tools import TOOLS_DIR
from repo2ree_core.execution.tracing import RECORD_PREFIX, TraceRecord, described_traced, read_trace
from repo2ree_protocol.tools import find_tool
from repo2ree_ree.capture import NotCaptured, RunCaptures
from repo2ree_ree.reserved_paths import RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT
from repo2ree_ree.tracing import (
    FileAccess,
    NetworkAccess,
    NetworkDifference,
    NetworkEndpoint,
    ProcessesStarted,
    ProgramsDifference,
)

STEP = ".ree/step.sh"
FILES = CapturePolicy(turned_on=frozenset({"file_access"}))
CONNECT = (
    f'{sys.executable} -c "import socket; s = socket.socket(); s.settimeout(0.2); '
    "s.connect_ex(('10.255.255.1', 80)); u = socket.socket(socket.AF_UNIX); u.connect_ex('/nowhere.sock')\""
)


def _workspace(root: Path, script: str, activation: str = 'exec "$@"\n') -> Path:
    (root / ".ree").mkdir(parents=True)
    (root / STEP).write_text(script)
    (root / RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT).write_text(activation)
    return root


def _run(workspace: Path, capture: CapturePolicy = FILES, logged: list[str] | None = None) -> ScriptOutcome:
    return run_script(
        ScriptRun(
            workspace,
            "experiment",
            script=STEP,
            activation=RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
            capture=capture,
        ),
        log=lambda _stream, _level, message: (logged or []).append(message),
    )


def _processes(outcome: ScriptOutcome) -> ProcessesStarted:
    assert outcome.captured is not None
    assert isinstance(outcome.captured.processes, ProcessesStarted), outcome.captured.processes
    return outcome.captured.processes


def _programs(outcome: ScriptOutcome) -> set[str]:
    return {Path(program.program).name for program in _processes(outcome).programs}


def test_a_run_records_what_its_script_started_and_not_what_the_activation_or_ree_did(tmp_path: Path) -> None:
    workspace = _workspace(
        tmp_path, "ls > /dev/null\nmkdir -p out\necho hi > out/a.txt\n", 'date > /dev/null\nexec "$@"\n'
    )

    outcome = _run(workspace)

    assert outcome.status == "succeeded"
    assert _programs(outcome) == {"ls", "mkdir"}
    assert _processes(outcome).started == 2
    assert not list(workspace.glob(f"{RECORD_PREFIX}*"))


def test_a_run_records_the_network_its_script_reached_out_to(tmp_path: Path) -> None:
    outcome = _run(_workspace(tmp_path, f"{CONNECT}\n"))

    assert outcome.captured is not None
    network = outcome.captured.network
    assert isinstance(network, NetworkAccess)
    assert {(use.call, use.family, use.address, use.port) for use in network.uses} == {
        ("connect", "inet", "10.255.255.1", 80),
        ("connect", "unix", "/nowhere.sock", None),
    }
    assert {use.outcome for use in network.uses if use.family == "unix"} == {"failed"}


def test_file_access_is_off_by_default_and_names_what_the_script_changed_when_on(tmp_path: Path) -> None:
    script = "mkdir -p out\necho hi > out/a.txt\nmv out/a.txt out/b.txt\nrm out/b.txt\n"

    by_default = _run(_workspace(tmp_path / "default", script), CapturePolicy())
    turned_on = _run(_workspace(tmp_path / "on", script))

    assert by_default.captured is not None
    assert by_default.captured.file_access == NotCaptured(reason="turned_off")
    assert isinstance(by_default.captured.processes, ProcessesStarted)
    assert turned_on.captured is not None
    files = turned_on.captured.file_access
    assert isinstance(files, FileAccess)
    changed = {(access.file, access.access) for access in files.accesses if access.access != "read"}
    assert {
        ("out", "created_directory"),
        ("out/a.txt", "written"),
        ("out/a.txt", "renamed_from"),
        ("out/b.txt", "renamed_to"),
        ("out/b.txt", "deleted"),
    } <= changed


RECORDER_NAME = "ree-file-access-recorder"
FILES_SCRIPT = (
    "for i in 1 2 3; do cat data.txt > /dev/null; done\n"
    "cat missing.txt 2>/dev/null\nmkdir -p out\nmv data.txt out/data.txt\n"
)
FILES_SEEN = {
    ("data.txt", "read", 3),
    ("data.txt", "renamed_from", 1),
    ("out/data.txt", "renamed_to", 1),
    ("out", "created_directory", 1),
}


def _files_run(workspace: Path) -> set[tuple[str, str, int]]:
    (workspace / "data.txt").write_text("x\n")
    outcome = _run(workspace)
    assert outcome.captured is not None
    files = outcome.captured.file_access
    assert isinstance(files, FileAccess), files
    assert isinstance(outcome.captured.processes, ProcessesStarted)
    return {(access.file, access.access, access.times) for access in files.accesses}


def _recorder_only(monkeypatch: pytest.MonkeyPatch, recorder: str | None) -> None:
    monkeypatch.setattr(tools_module, "find_tool", lambda name: recorder if name == RECORDER_NAME else find_tool(name))


@pytest.mark.skipif(shutil.which(RECORDER_NAME) is None, reason="the file access recorder is not built here")
def test_where_the_recorder_can_record_it_records_the_file_access_and_strace_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = tracing_module._recorded_files
    recorded: list[str | None] = []

    def spied(path: Path, tally: tracing_module.Tally) -> str | None:
        recorded.append(read(path, tally))
        return recorded[-1]

    monkeypatch.setattr(tracing_module, "_recorded_files", spied)
    workspace = _workspace(tmp_path, FILES_SCRIPT)

    seen = _files_run(workspace)

    assert recorded == [None], "the recorder's record was read, and it recorded"
    assert seen >= FILES_SEEN
    assert not {file for file, _, _ in seen if "missing" in file}
    assert not list(workspace.glob(f"{RECORD_PREFIX}*"))


def test_without_the_recorder_strace_records_the_same_file_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _recorder_only(monkeypatch, None)

    seen = _files_run(_workspace(tmp_path, FILES_SCRIPT))

    assert seen >= FILES_SEEN
    assert not {file for file, _, _ in seen if "missing" in file}


def test_a_recorder_this_kernel_refuses_leaves_the_file_access_to_strace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusing = tmp_path / RECORDER_NAME
    refusing.write_text("#!/bin/sh\necho 'seccomp refused the filter' >&2\nexit 1\n")
    refusing.chmod(0o755)
    _recorder_only(monkeypatch, str(refusing))

    seen = _files_run(_workspace(tmp_path / "workspace", FILES_SCRIPT))

    assert seen >= FILES_SEEN


def _recorded(tmp_path: Path, strace: str, recorder: list[object] | str) -> TraceRecord:
    tmp_path.mkdir(parents=True, exist_ok=True)
    record = _trace(tmp_path, strace)
    record.recorder.write_text("")
    text = recorder if isinstance(recorder, str) else "".join(json.dumps(line) + "\n" for line in recorder)
    record.files.write_text(text)
    return record


_STARTED = f'10  execve("/bin/sh", ["sh", "{STEP}"], 0x1 /* 3 vars */) = 0\n'


def test_the_recorders_record_counts_repeats_and_leaves_out_what_was_not_there_or_named_nothing(tmp_path: Path) -> None:
    record = _recorded(
        tmp_path,
        _STARTED,
        [
            {"event": "access", "call": "openat", "path": "data.csv", "flags": 0, "found": True},
            {"event": "access", "call": "openat", "path": "gone.csv", "flags": 0, "found": False},
            {"event": "access", "call": "openat", "path": "out.csv", "flags": 0o1101, "found": None},
            {"event": "access", "call": "renameat2", "path": "out.csv", "to": "final.csv"},
            {"event": "access", "call": "unlinkat", "path": "tmp"},
            {"event": "access", "call": "openat", "path": "", "flags": 0, "found": True},
            {"event": "access", "call": "renameat2", "path": "a", "to": ""},
            {"event": "repeated", "line": 0, "times": 4},
        ],
    )

    tally, why = read_trace(record, ("sh", STEP))

    assert why is None
    assert tally is not None
    assert tally.files_unrecorded is None
    assert dict(tally.files) == {
        ("data.csv", "read"): 5,
        ("out.csv", "written"): 1,
        ("out.csv", "renamed_from"): 1,
        ("final.csv", "renamed_to"): 1,
        ("tmp", "deleted"): 1,
    }
    assert not record.files.exists()
    assert not record.recorder.exists()


def test_a_recorder_that_could_not_record_fails_the_file_access_alone(tmp_path: Path) -> None:
    refused = _recorded(tmp_path / "refused", _STARTED, [{"event": "unrecorded", "detail": "no socket"}])
    (tmp_path / "missing").mkdir()
    missing = _trace(tmp_path / "missing", _STARTED)
    missing.recorder.write_text("")

    refused_tally, refused_why = read_trace(refused, ("sh", STEP))
    missing_tally, _ = read_trace(missing, ("sh", STEP))

    assert refused_why is None
    assert refused_tally is not None
    assert refused_tally.files_unrecorded == "the file access recorder could not record: no socket"
    assert missing_tally is not None
    assert missing_tally.files_unrecorded is not None
    assert "wrote no record" in missing_tally.files_unrecorded


def test_a_record_cut_short_keeps_what_it_had_written(tmp_path: Path) -> None:
    whole = json.dumps({"event": "access", "call": "openat", "path": "a.txt", "flags": 0, "found": True})
    record = _recorded(tmp_path, _STARTED, whole + '\n{"event": "acc')

    tally, _ = read_trace(record, ("sh", STEP))

    assert tally is not None
    assert tally.files_unrecorded is None
    assert dict(tally.files) == {("a.txt", "read"): 1}


def test_the_trace_leaves_the_script_its_stderr_and_its_exit_code(tmp_path: Path) -> None:
    outcome = _run(_workspace(tmp_path, "echo oops >&2\nexit 7\n"))

    assert (outcome.status, outcome.exit_code) == ("failed", 7)
    assert outcome.captured_stderr.strip() == "oops"
    assert isinstance(_processes(outcome), ProcessesStarted)


def test_without_strace_the_script_still_runs_and_the_traces_say_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools_module, "find_tool", lambda _name: None)
    workspace = _workspace(tmp_path, "echo ran > ran.txt\n")

    outcome = _run(workspace)

    assert outcome.status == "succeeded"
    assert (workspace / "ran.txt").read_text() == "ran\n"
    assert outcome.captured is not None
    for traced in (outcome.captured.processes, outcome.captured.network, outcome.captured.file_access):
        assert traced == NotCaptured(
            reason="failed", detail=f"strace is not available for {platform.machine()} where the script ran"
        )
    assert not list(workspace.glob(f"{RECORD_PREFIX}*"))
    assert not (workspace / TOOLS_DIR).exists()


def test_a_strace_that_cannot_trace_leaves_the_script_running_and_names_its_complaint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusing = tmp_path / "strace"
    refusing.write_text("#!/bin/sh\necho 'ptrace: Operation not permitted' >&2\nexit 1\n")
    refusing.chmod(0o755)
    monkeypatch.setattr(tools_module, "find_tool", lambda _name: str(refusing))
    workspace = _workspace(tmp_path / "workspace", "echo ran > ran.txt\n")

    outcome = _run(workspace, CapturePolicy())

    assert outcome.status == "succeeded"
    assert (workspace / "ran.txt").is_file()
    assert outcome.captured is not None
    assert outcome.captured.processes == NotCaptured(reason="failed", detail="ptrace: Operation not permitted")
    assert not (workspace / TOOLS_DIR).exists(), "ree takes back the tools it put next to the script"


def test_turning_every_trace_off_runs_no_strace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_name: str) -> str:
        raise AssertionError("strace looked up although nothing is traced")

    monkeypatch.setattr(tools_module, "find_tool", refuse)
    off = CapturePolicy(turned_off=frozenset({"processes", "network"}))

    outcome = _run(_workspace(tmp_path, "true\n"), off)

    assert outcome.captured is not None
    assert outcome.captured.processes == NotCaptured(reason="turned_off")
    assert outcome.captured.network == NotCaptured(reason="turned_off")


def _trace(tmp_path: Path, text: str) -> TraceRecord:
    record = TraceRecord(tmp_path / f"{RECORD_PREFIX}synthetic")
    record.path.write_text(text)
    return record


def test_a_script_the_trace_never_saw_start_fails_the_traces_rather_than_recording_nothing(tmp_path: Path) -> None:
    record = _trace(tmp_path, '10  execve("/usr/bin/docker", ["docker", "run", "image"], 0x1 /* 3 vars */) = 0\n')

    tally, why = read_trace(record, ("sh", STEP))

    assert tally is None
    assert why is not None
    assert "did not run where the trace could follow it" in why
    assert not record.path.exists()


def test_the_script_is_its_own_subtree_resumed_calls_joined_and_threads_not_counted(tmp_path: Path) -> None:
    record = _trace(
        tmp_path,
        "\n".join(
            (
                "10  clone(child_stack=NULL, flags=SIGCHLD) = 11",
                '11  execve("/usr/bin/uname", ["uname", "-n"], 0x1 /* 3 vars */) = 0',
                f'10  execve("/bin/sh", ["sh", "{STEP}"], 0x1 /* 3 vars */) = 0',
                "10  clone3({flags=CLONE_VM, exit_signal=SIGCHLD, stack=0x1} <unfinished ...>",
                '12  execve("/usr/bin/python3", ["python3"], 0x1 /* 3 vars */) = 0',
                "10  <... clone3 resumed> => {parent_tid=[12]}, 88) = 12",
                "12  clone3({flags=CLONE_VM|CLONE_THREAD, stack=0x1}, 88) = 13",
                '13  connect(3, {sa_family=AF_INET, sin_port=htons(443), sin_addr=inet_addr("192.0.2.7")}, 16) = 0',
                '12  openat(AT_FDCWD, "results/out.csv", O_WRONLY|O_CREAT|O_TRUNC|O_CLOEXEC, 0666) = 4',
                '12  openat(AT_FDCWD, "missing", O_RDONLY) = -1 ENOENT (No such file or directory)',
                "",
            )
        ),
    )

    tally, why = read_trace(record, ("sh", STEP))

    assert why is None
    assert tally is not None
    assert dict(tally.programs) == {"/usr/bin/python3": 1}
    assert tally.started == 1
    assert dict(tally.network) == {("connect", "inet", "192.0.2.7", 443, "succeeded"): 1}
    assert dict(tally.files) == {("results/out.csv", "written"): 1}


def _captures(processes: object, network: object) -> RunCaptures:
    off = NotCaptured(reason="turned_off")
    return RunCaptures.model_validate(
        {
            "processes": processes,
            "network": network,
            "file_access": off,
            "variables": off,
            "workspace_writes": off,
        }
    )


def test_a_review_tells_which_programs_and_endpoints_only_one_run_used_by_name_not_by_path() -> None:
    author = _captures(
        {
            "started": 2,
            "programs_total": 2,
            "programs": [
                {"program": "/nix/store/a-git/bin/git", "runs": 1},
                {"program": "/usr/bin/python3", "runs": 1},
            ],
        },
        {
            "uses_total": 1,
            "uses": [
                {
                    "call": "connect",
                    "family": "inet",
                    "address": "192.0.2.7",
                    "port": 443,
                    "outcome": "succeeded",
                    "times": 1,
                }
            ],
        },
    )
    reviewer = _captures(
        {"started": 1, "programs_total": 1, "programs": [{"program": "/opt/py/bin/python3", "runs": 1}]},
        {"uses_total": 0, "uses": []},
    )

    comparison = compared_traces_of(author, reviewer)

    assert comparison is not None
    assert comparison.programs == ProgramsDifference(only_author=("git",))
    assert comparison.network == NetworkDifference(
        only_author=(NetworkEndpoint(call="connect", family="inet", address="192.0.2.7", port=443),)
    )
    assert comparison.files_changed is None
    assert described_traced(comparison) == [
        "programs (for information): only the author's run ran git",
        "network (for information): only the author's run reached connect 192.0.2.7:443",
    ]
    off = NotCaptured(reason="turned_off")
    assert compared_traces_of(author, _captures(off, off)) is None
    assert compared_traces_of(None, reviewer) is None


def test_what_rees_own_tools_do_is_not_the_scripts_even_where_the_trace_has_no_root(tmp_path: Path) -> None:
    record = _trace(
        tmp_path,
        "\n".join(
            (
                '10  execve("/bin/sh", ["sh", ".ree/activate.sh"], 0x1 /* 3 vars */) = 0',
                '10  openat(AT_FDCWD, "/opt/venv/bin/activate", O_RDONLY) = 3',
                "10  clone(child_stack=NULL, flags=SIGCHLD) = 11",
                f'11  execve("./{TOOLS_DIR}/x86_64/syft", ["./{TOOLS_DIR}/x86_64/syft", "scan"], 0x1) = 0',
                '11  openat(AT_FDCWD, "/usr/lib/everything", O_RDONLY) = 3',
                "11  clone(child_stack=NULL, flags=SIGCHLD) = 12",
                '12  execve("/usr/bin/dpkg-query", ["dpkg-query"], 0x1 /* 3 vars */) = 0',
                '12  openat(AT_FDCWD, "/var/lib/dpkg/status", O_RDONLY) = 3',
                "10  clone(child_stack=NULL, flags=SIGCHLD) = 13",
                '13  execve("/opt/venv/bin/python", ["python"], 0x1 /* 3 vars */) = 0',
                "",
            )
        ),
    )

    tally, why = read_trace(record, None)

    assert why is None
    assert tally is not None
    assert dict(tally.programs) == {"/bin/sh": 1, "/opt/venv/bin/python": 1}
    assert tally.started == 1
    assert dict(tally.files) == {("/opt/venv/bin/activate", "read"): 1}

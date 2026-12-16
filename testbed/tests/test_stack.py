import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from repo2ree_testbed.stack import images as image_stack
from repo2ree_testbed.stack import workbench_cleanup as cleanup
from repo2ree_testbed.stack.process import descendants, kill_tree
from repo2ree_testbed.stack.stack import remove_state


def test_each_further_store_has_a_workbench_and_a_directory_of_its_own() -> None:
    assert image_stack.ImageStack.workbench_name(3) == "repo2ree-workbench-3"
    store = image_stack.ImageStack.store_environment(3)
    assert (store["REPO2REE_STORE_ID"], store["REPO2REE_STORE_DIR"]) == ("lab-3", f"{image_stack.STORE_ROOT}/lab-3")


def test_global_cleanup_takes_only_unused_anonymous_volumes(monkeypatch: pytest.MonkeyPatch) -> None:
    anonymous = "a" * 64
    listed = [anonymous, "unrelated-volume"]
    monkeypatch.setattr(cleanup, "lines", lambda args: listed if "dangling=true" in args else [])

    assert cleanup.global_volumes() == [anonymous]


OWNER = "repo2ree.resource-owner"
STARTER = "repo2ree.started-by"
HERE = "0123456789ab"
OTHER = "fedcba987654"


def machines(monkeypatch: pytest.MonkeyPatch, listed: list[str]) -> None:
    monkeypatch.setattr(cleanup, "lines", lambda args: listed if f"label={OWNER}" in args else [])
    monkeypatch.setattr(cleanup, "starter", lambda: HERE)


def test_global_cleanup_takes_the_machines_of_stacks_whose_clients_here_no_longer_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machines(
        monkeypatch,
        [
            f"e2e-live-1\t{OWNER}=e2e-live,{STARTER}={HERE}",
            f"e2e-dead-1\tother=x,{OWNER}=e2e-dead,{STARTER}={HERE}",
            f"e2e-dead-2\t{OWNER}=e2e-dead,{STARTER}={HERE}",
            f"other-name\t{OWNER}=e2e-plain,{STARTER}={HERE}",
        ],
    )
    running = [
        ("/usr/bin/docker", "run", "--rm", "--init", "--name", "e2e-live-1", "--hostname", "bare", "image"),
        ("python", "-m", "pytest", "--name", "e2e-dead-1"),
    ]

    assert cleanup.orphaned_owners(running, []) == ["e2e-dead"]
    assert cleanup.orphaned_owners([], []) == ["e2e-dead", "e2e-live"]


def test_global_cleanup_leaves_the_machines_another_running_dev_container_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machines(monkeypatch, [f"e2e-theirs-1\t{OWNER}=e2e-theirs,{STARTER}={OTHER}"])

    assert cleanup.orphaned_owners([], [OTHER + "0" * 52]) == []
    assert cleanup.orphaned_owners([], [HERE + "0" * 52]) == ["e2e-theirs"]


def test_global_cleanup_leaves_the_machines_started_outside_any_container(monkeypatch: pytest.MonkeyPatch) -> None:
    machines(
        monkeypatch,
        [
            f"e2e-host-1\t{OWNER}=e2e-host,{STARTER}=laptop",
            f"e2e-unmarked-1\t{OWNER}=e2e-unmarked",
        ],
    )

    assert cleanup.orphaned_owners([], []) == []


def test_running_commands_are_read_from_each_process_command_line(tmp_path: Path) -> None:
    (tmp_path / "12").mkdir()
    (tmp_path / "12/cmdline").write_bytes(b"docker\0run\0--name\0e2e-a-1\0")
    (tmp_path / "13").mkdir()
    (tmp_path / "13/cmdline").write_bytes(b"")
    (tmp_path / "self").mkdir()

    assert cleanup.running_commands(tmp_path) == [("docker", "run", "--name", "e2e-a-1")]


def test_stack_clis_reject_invalid_combinations() -> None:
    commands = (
        ["images", "up", "--compute-locations", "0"],
        ["e2e", "--script", "walkthrough.py"],
        ["e2e", "--script", "suite.py", "--tier", "t", "--jobs", "2"],
        ["e2e", "--script", "suite.py", "--tier", "t", "--select", "test_x"],
        [
            "image-suite",
            "--suite",
            "showcase",
            "--compute-locations",
            "1",
            "--images",
            "published",
        ],
        [
            "image-suite",
            "--suite",
            "showcase",
            "--compute-locations",
            "1",
            "--images",
            "published",
            "--repository",
            "registry/team",
            "--tag",
            "revision-1",
            "--existing",
        ],
    )
    for command in commands:
        result = subprocess.run([sys.executable, "-m", "repo2ree_testbed", *command], check=False, capture_output=True)
        assert result.returncode == 2


def _alive(pid: int) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def test_a_killed_workbench_takes_the_processes_it_started_with_it(tmp_path: Path) -> None:
    started = tmp_path / "started"
    script = (
        "import subprocess, time\n"
        "child = subprocess.Popen(['sleep', '60'], start_new_session=True)\n"
        f"open({str(started)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    workbench = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
    deadline = time.monotonic() + 10
    while not (started.exists() and started.read_text()):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    executor = int(started.read_text())
    assert executor in descendants(workbench.pid)

    kill_tree(workbench)

    assert workbench.returncode == -signal.SIGKILL
    deadline = time.monotonic() + 5
    while _alive(executor):
        assert time.monotonic() < deadline, "the executor outlived its workbench"
        time.sleep(0.05)


def test_state_a_stack_cannot_remove_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(shutil, "rmtree", lambda *_, **__: None)

    assert remove_state(state) is False


def test_state_a_stack_removed_is_gone(tmp_path: Path) -> None:
    state = tmp_path / "state"
    (state / "store").mkdir(parents=True)

    assert remove_state(state) is True
    assert not state.exists()

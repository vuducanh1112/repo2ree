from __future__ import annotations

import zipfile

from system_client import RESULT
from typed_client import Client, NewRee

from repo2ree_testbed.api_models import (
    InferenceDag,
    InferenceRule,
    ObservedHardware,
    ObservedKernel,
    ObservedVariables,
    ProcessesStarted,
    WorkspaceWrites,
)
from repo2ree_testbed.showcases import PYTHON_VENV

F = PYTHON_VENV


def test_a_pip_venv_is_inferred_built_run_sealed_and_released(client: Client, new_ree: NewRee) -> None:
    ree_id = new_ree()
    client.upload_source(ree_id, F)
    assert client.evaluate(ree_id, watch=F.watch).status == "succeeded"

    build = client.infer(ree_id, "build_experiment_environment")
    assert build.decision.dag == InferenceDag.BUILD_EXPERIMENT_ENVIRONMENT
    body = build.body_of(InferenceRule.PIP_REQUIREMENTS)
    assert "python -m venv" in body
    assert "docker build" not in body

    run = client.build_experiment_environment(ree_id, F)
    assert run.status == "succeeded", client.logs(ree_id, run)
    checked = client.ree(ree_id).subject.receipts.check_working_environment
    assert checked is not None
    hardware = checked.working_environment.hardware
    assert isinstance(hardware, ObservedHardware), f"the check records the hardware it ran on: {hardware}"
    assert hardware.host.container, "the check ran on the showcase's machine, a container"
    assert isinstance(checked.working_environment.kernel, ObservedKernel), checked.working_environment.kernel
    built = client.ree(ree_id).subject.receipts.build_experiment_environment
    assert built is not None
    assert isinstance(built.working_environment.kernel, ObservedKernel), built.working_environment.kernel
    assert built.working_environment.software == checked.working_environment.software, "one machine, one SBOM"

    activate = client.infer(ree_id, "activate_experiment_environment").first_body()
    assert "tar -xzf" in activate
    assert "VENV_DIR=/tmp/ree-venv" in activate
    assert 'exec "$@"' in activate
    run = client.activate(ree_id, F)
    assert run.status == "succeeded", client.logs(ree_id, run)

    assert "exit 64" in client.infer(ree_id, "experiment_run", experiment=F.experiment).first_body()
    run = client.run_experiment(ree_id, F)
    logs = client.logs(ree_id, run)
    assert run.status == "succeeded", logs
    assert "Pandas Hello World" in logs
    ran = client.ree(ree_id).subject.receipts.experiments[F.experiment]
    captured = ran.run.captured
    assert captured is not None, "the run records what it captured"
    seen = ran.activation.variables
    assert isinstance(seen, ObservedVariables), f"the run records the variables its script saw: {seen}"
    writes = captured.workspace_writes
    assert isinstance(writes, WorkspaceWrites), f"the run records what it wrote in the workspace: {writes}"
    assert writes.created + writes.modified > 0, "the experiment writes its output in the workspace"
    hardware = ran.activation.experiment_environment.hardware
    assert isinstance(hardware, ObservedHardware), f"the run records the hardware it ran on: {hardware}"
    assert hardware.limits.usable_cpus >= 1
    processes = captured.processes
    assert isinstance(processes, ProcessesStarted), f"the run records the processes its script started: {processes}"
    assert any(program.program.endswith("python") or "python3" in program.program for program in processes.programs)
    path = seen.named("PATH")
    assert path is not None
    assert path.set_by == "activation", "inside the activation, the venv changes PATH"
    assert all(variable.value is None for variable in seen.variables), "no variable is declared, so none has a value"

    assert client.generate_sbom(ree_id, watch=F.watch).status == "succeeded"
    assert client.cross_check_sbom(ree_id, watch=F.watch).status == "succeeded"
    checked = client.ree(ree_id).subject.receipts.cross_check_sbom
    assert checked is not None
    assert checked.declared_direct_total > 0
    assert (checked.observed_matched, checked.version_mismatches) == (checked.declared_direct_total, 0), (
        "every requirement pinned in requirements.txt is in the venv at its pinned version"
    )

    assert client.seal(ree_id, watch=F.watch).status == "succeeded"
    assert f"ree/results/{F.experiment}/{RESULT}" in zipfile.ZipFile(client.archive(ree_id, "sealed")).namelist()

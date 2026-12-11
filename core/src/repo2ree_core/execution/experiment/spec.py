from __future__ import annotations

from dataclasses import dataclass, field

from repo2ree_core.execution.capture import CapturePolicy
from repo2ree_core.execution.launch import Launch
from repo2ree_ree.paths import validate_relative_path


@dataclass(frozen=True)
class RunnableSpec:
    activate_script: str
    run_script: str = ""
    output_paths: tuple[str, ...] = ()
    launch: Launch | None = None
    capture: CapturePolicy = field(default_factory=CapturePolicy)
    observed_environment: tuple[str, ...] | None = None
    observed_experiment_environment: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.run_script:
            validate_relative_path(self.run_script)
        elif self.output_paths:
            raise ValueError("the activation alone has no outputs")
        validate_relative_path(self.activate_script)
        for path in self.output_paths:
            validate_relative_path(path)

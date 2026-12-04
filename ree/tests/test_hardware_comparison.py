from __future__ import annotations

import pytest
from pydantic import ValidationError

from repo2ree_ree.hardware import (
    HardwareDifference,
    HardwareObservation,
    ObservedCpu,
    ObservedGpu,
    ObservedHost,
    ObservedLimits,
    compared_hardware,
)


def _machine(host: str, *, flags: tuple[str, ...], gpus: tuple[ObservedGpu, ...] = ()) -> HardwareObservation:
    return HardwareObservation(
        host=ObservedHost(hostname=host, kernel="6.1.0", architecture="x86_64"),
        cpu=ObservedCpu(model="Xeon", sockets=1, cores=8, logical_cpus=16, flags=flags),
        limits=ObservedLimits(usable_cpus=16),
        gpus=gpus,
        probes=(),
    )


def test_two_machines_alike_but_for_their_names_do_not_differ() -> None:
    comparison = compared_hardware(_machine("a", flags=("avx2",)), _machine("b", flags=("avx2",)))

    assert comparison.same
    assert (comparison.author_host, comparison.reviewer_host) == ("a", "b")


def test_a_comparison_names_each_aspect_that_differs_and_the_flags_only_one_cpu_has() -> None:
    gpu = ObservedGpu(pci_address="0000:17:00.0", vendor_id="10de", device_id="2330", model="H100")
    author = _machine("a", flags=("avx2", "avx512f"), gpus=(gpu,))
    reviewer = _machine("b", flags=("avx2", "sha_ni"))

    comparison = compared_hardware(author, reviewer)

    assert [(difference.aspect, difference.author, difference.reviewer) for difference in comparison.differences] == [
        ("gpus", 1, 0),
        ("gpu_models", "H100", None),
    ]
    assert comparison.cpu_flags_only_author == ("avx512f",)
    assert comparison.cpu_flags_only_reviewer == ("sha_ni",)
    assert not comparison.same


def test_a_difference_has_the_two_machines_differ() -> None:
    with pytest.raises(ValidationError, match="differ"):
        HardwareDifference(aspect="kernel", author="6.1.0", reviewer="6.1.0")

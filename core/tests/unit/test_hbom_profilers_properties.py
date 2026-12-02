from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from repo2ree_core.analysis.hbom.cpu_profiler import parse_cache_size, parse_cpuinfo
from repo2ree_core.analysis.hbom.gpu_profiler import parse_lspci_mm, parse_nvidia_smi
from repo2ree_core.analysis.hbom.memory_profiler import parse_dmidecode_memory

pytestmark = pytest.mark.property

_NOISE = st.text(alphabet=st.sampled_from(["\n", "\t", " ", "0", "1", "a", ":", ",", '"', "x", "G", "B"]), max_size=200)


class TestParsersNeverRaise:
    @given(_NOISE)
    def test_cpuinfo(self, text: str) -> None:
        parse_cpuinfo(text)

    @given(_NOISE)
    def test_dmidecode(self, text: str) -> None:
        parse_dmidecode_memory("Memory Device\n" + text)

    @given(_NOISE)
    def test_lspci(self, text: str) -> None:
        parse_lspci_mm(text)

    @given(_NOISE)
    def test_nvidia_smi(self, text: str) -> None:
        parse_nvidia_smi(text)

    @given(_NOISE)
    def test_cache_size(self, text: str) -> None:
        parse_cache_size(text)


class TestCpuinfo:
    @given(st.integers(min_value=1, max_value=20))
    def test_one_block_per_processor(self, n: int) -> None:
        text = "\n\n".join(f"processor\t: {i}\nmodel name\t: X" for i in range(n))
        assert len(parse_cpuinfo(text)) == n


class TestCacheSize:
    @given(st.integers(min_value=0, max_value=1 << 20), st.sampled_from(["", "K", "M", "G", "k"]))
    def test_units_scale_by_1024(self, value: int, unit: str) -> None:
        scale = {"": 1, "K": 1024, "k": 1024, "M": 1024**2, "G": 1024**3}[unit]
        assert parse_cache_size(f"{value}{unit}") == value * scale


class TestDmidecode:
    @given(st.integers(min_value=1, max_value=1 << 16), st.sampled_from(["MB", "GB"]))
    def test_sizes_are_bytes(self, value: int, unit: str) -> None:
        (module,) = parse_dmidecode_memory(f"Memory Device\n\tSize: {value} {unit}\n\tLocator: A\n")
        assert module.size_bytes == value * {"MB": 1024**2, "GB": 1024**3}[unit]

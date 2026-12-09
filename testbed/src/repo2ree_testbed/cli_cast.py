from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict

from repo2ree_testbed.cli_session import TEST_DIR_VARIABLE

CAST = "cli-session.cast"
WIDTH = 160
HEIGHT = 48
IDLE_SECONDS = 2.0

type Stream = Literal["stdout", "stderr"]


class Printed(NamedTuple):
    at: float
    stream: Stream
    data: bytes


class Header(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: Literal[2] = 2
    width: int = WIDTH
    height: int = HEIGHT
    timestamp: int
    idle_time_limit: float = IDLE_SECONDS
    title: str


def cast_file() -> Path | None:
    directory = os.environ.get(TEST_DIR_VARIABLE)
    return Path(directory) / "artifacts" / CAST if directory else None

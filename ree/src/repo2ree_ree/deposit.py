from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from repo2ree_ree.primitives import Digest, Doi

Archive = Literal["zenodo", "dataverse"]
RecordState = Literal["draft", "published"]
DoiLink = Literal["declared", "archive_only"]


class _DepositModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DoiReservation(_DepositModel):
    archive: Archive
    doi: Doi
    record_url: str = Field(min_length=1)


class Deposit(_DepositModel):
    archive: Archive
    doi: Doi
    record_url: str = Field(min_length=1)
    ree_digest: Digest
    link: DoiLink
    file_name: str = Field(min_length=1)
    size: int = Field(ge=0)
    md5: str = Field(pattern=r"^[0-9a-f]{32}$")
    uploaded: bool
    state: RecordState

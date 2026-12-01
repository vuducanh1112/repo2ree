from __future__ import annotations

import hashlib
import json
import re
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from pydantic import BaseModel, ConfigDict, Field

from repo2ree_ree.deposit import Archive, Deposit, RecordState
from repo2ree_ree.model import Contributor, Ree, ReeDefinition
from repo2ree_ree.primitives import Digest, Doi, SpdxLicenseId

ArchiveFailure = Literal["precondition", "validation", "unavailable"]
_CHUNK = 1 << 20
_TIMEOUT = 300
_ORCID = re.compile(r"^(?:https?://orcid\.org/)?(\d{4}-\d{4}-\d{4}-\d{3}[\dX])$")


class ArchiveError(Exception):
    def __init__(self, message: str, *, category: ArchiveFailure) -> None:
        super().__init__(message)
        self.category: ArchiveFailure = category


class ArchiveTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    archive: Archive
    server: str = Field(pattern=r"^https?://[^\s/]+")
    token: str = Field(min_length=1, repr=False)
    collection: str | None = None
    contact_email: str | None = None
    subject: str = "Other"


class RecordMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    version: str = ""
    website: str = ""
    keywords: tuple[str, ...] = ()
    creators: tuple[Contributor, ...] = Field(min_length=1)
    license: SpdxLicenseId
    ree_digest: Digest | None = None

    @property
    def notes(self) -> str:
        lines = ["A reproducible execution environment (REE) made with repo2ree."]
        if self.ree_digest is not None:
            lines.append(f"ree_digest: {self.ree_digest}")
        if self.website:
            lines.append(f"The work it reproduces: {self.website}")
        return "\n".join(lines)


def record_metadata(definition: ReeDefinition, ree_digest: Digest | None) -> RecordMetadata:
    catalog = definition.catalog
    missing = [
        what
        for what, given in (
            ("a name (--name)", definition.name.strip()),
            ("a description (--description)", catalog.description.strip()),
            ("a named contributor (--contributor)", any(person.name.strip() for person in catalog.contributors)),
            ("a license (--license)", catalog.license),
        )
        if not given
    ]
    if missing:
        raise ArchiveError(
            f"an archive's record needs {', '.join(missing)}: declare it with `ree patch-ree-definition`",
            category="precondition",
        )
    return RecordMetadata(
        title=definition.name,
        description=catalog.description,
        version=catalog.version,
        website=catalog.website,
        keywords=catalog.keywords,
        creators=tuple(person for person in catalog.contributors if person.name.strip()),
        license=SpdxLicenseId(str(catalog.license)),
        ree_digest=ree_digest,
    )


@dataclass(frozen=True)
class HeldFile:
    name: str
    md5: str
    size: int


@dataclass(frozen=True)
class Draft:
    doi: Doi
    record_url: str
    state: RecordState
    files: tuple[HeldFile, ...]
    handle: str


class ArchiveClient(Protocol):
    def reserve(self, metadata: RecordMetadata) -> Draft: ...

    def find(self, doi: Doi) -> Draft: ...

    def describe(self, draft: Draft, metadata: RecordMetadata) -> None: ...

    def upload(self, draft: Draft, name: str, path: Path) -> HeldFile: ...

    def remove(self, draft: Draft, name: str) -> None: ...

    def publish(self, draft: Draft) -> None: ...


def archive_client(target: ArchiveTarget) -> ArchiveClient:
    if target.archive == "zenodo":
        return ZenodoClient(target)
    return DataverseClient(target)


def file_md5(path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _orcid(identifier: str) -> str | None:
    found = _ORCID.match(identifier.strip())
    return found.group(1) if found else None


class _Http:
    def __init__(self, target: ArchiveTarget, auth: dict[str, str]) -> None:
        self.server = target.server.rstrip("/")
        self.auth = auth

    def call(
        self,
        method: str,
        url: str,
        *,
        body: Any = None,
        data: bytes | Iterator[bytes] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        sent = dict(self.auth) | (headers or {})
        if body is not None:
            data = json.dumps(body).encode()
            sent["Content-Type"] = "application/json"
        address = url if url.startswith(("http://", "https://")) else self.server + url
        request = Request(address, data=data, method=method)  # noqa: S310
        for key, value in sent.items():
            request.add_header(key, value)
        try:
            with urlopen(request, timeout=_TIMEOUT) as response:  # noqa: S310
                raw = response.read()
        except HTTPError as exc:
            said = exc.read().decode(errors="replace")[:500]
            category: ArchiveFailure = (
                "unavailable" if exc.code >= 500 else "precondition" if exc.code in (401, 403, 404) else "validation"
            )
            raise ArchiveError(f"{method} {url} answered {exc.code}: {said}", category=category) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ArchiveError(f"{self.server} is out of reach: {exc}", category="unavailable") from exc
        return json.loads(raw) if raw.strip() else None


def _streamed(path: Path) -> Iterator[bytes]:
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK):
            yield chunk


class ZenodoClient:
    def __init__(self, target: ArchiveTarget) -> None:
        self.http = _Http(target, {"Authorization": f"Bearer {target.token}"})

    def reserve(self, metadata: RecordMetadata) -> Draft:
        created = self.http.call(
            "POST", "/api/deposit/depositions", body={"metadata": self._metadata(metadata) | {"prereserve_doi": True}}
        )
        return self._draft(created)

    def find(self, doi: Doi) -> Draft:
        found = re.fullmatch(r"10\.\d+/zenodo\.(\d+)", str(doi))
        if found is None:
            raise ArchiveError(f"{doi} is not a DOI Zenodo reserves", category="precondition")
        return self._draft(self.http.call("GET", f"/api/deposit/depositions/{found.group(1)}"))

    def describe(self, draft: Draft, metadata: RecordMetadata) -> None:
        self.http.call("PUT", f"/api/deposit/depositions/{draft.handle}", body={"metadata": self._metadata(metadata)})

    def upload(self, draft: Draft, name: str, path: Path) -> HeldFile:
        bucket = self.http.call("GET", f"/api/deposit/depositions/{draft.handle}")["links"]["bucket"]
        put = self.http.call(
            "PUT",
            f"{bucket}/{quote(name)}",
            data=_streamed(path),
            headers={"Content-Type": "application/octet-stream", "Content-Length": str(path.stat().st_size)},
        )
        return HeldFile(name=name, md5=str(put["checksum"]).removeprefix("md5:"), size=int(put["size"]))

    def remove(self, draft: Draft, name: str) -> None:
        listed = self.http.call("GET", f"/api/deposit/depositions/{draft.handle}/files") or []
        for held in listed:
            if held["filename"] == name:
                self.http.call("DELETE", f"/api/deposit/depositions/{draft.handle}/files/{held['id']}")

    def publish(self, draft: Draft) -> None:
        self.http.call("POST", f"/api/deposit/depositions/{draft.handle}/actions/publish")

    def _draft(self, record: dict[str, Any]) -> Draft:
        metadata = record.get("metadata") or {}
        doi = record.get("doi") or (metadata.get("prereserve_doi") or {}).get("doi")
        if not doi:
            raise ArchiveError("Zenodo reserved no DOI for the deposition", category="unavailable")
        files = tuple(
            HeldFile(name=held["filename"], md5=held["checksum"].removeprefix("md5:"), size=int(held["filesize"]))
            for held in record.get("files") or ()
        )
        published = bool(record.get("submitted")) or record.get("state") == "done"
        links = record.get("links") or {}
        url = (
            f"{self.http.server}/records/{record['id']}"
            if published
            else links.get("html") or f"{self.http.server}/uploads/{record['id']}"
        )
        return Draft(
            doi=Doi(doi),
            record_url=url,
            state="published" if published else "draft",
            files=files,
            handle=str(record["id"]),
        )

    @staticmethod
    def _metadata(metadata: RecordMetadata) -> dict[str, Any]:
        creators = []
        for person in metadata.creators:
            creator: dict[str, str] = {"name": person.name}
            if person.affiliation_name:
                creator["affiliation"] = person.affiliation_name
            if orcid := _orcid(person.identifier):
                creator["orcid"] = orcid
            creators.append(creator)
        described: dict[str, Any] = {
            "upload_type": "software",
            "title": metadata.title,
            "description": metadata.description,
            "creators": creators,
            "access_right": "open",
            "license": str(metadata.license).lower(),
            "notes": metadata.notes,
        }
        if metadata.version:
            described["version"] = metadata.version
        if metadata.keywords:
            described["keywords"] = list(metadata.keywords)
        if metadata.website:
            described["related_identifiers"] = [
                {"identifier": metadata.website, "relation": "isSupplementTo", "scheme": "url"}
            ]
        return described


class DataverseClient:
    def __init__(self, target: ArchiveTarget) -> None:
        self.target = target
        self.http = _Http(target, {"X-Dataverse-key": target.token})

    def reserve(self, metadata: RecordMetadata) -> Draft:
        if not self.target.collection:
            raise ArchiveError("a Dataverse deposit names its --collection", category="validation")
        version = self._version(metadata)
        created = self.http.call(
            "POST", f"/api/dataverses/{quote(self.target.collection)}/datasets", body={"datasetVersion": version}
        )
        return self.find(Doi(str(created["data"]["persistentId"]).removeprefix("doi:")))

    def find(self, doi: Doi) -> Draft:
        dataset = self.http.call("GET", self._at("/api/datasets/:persistentId/", doi))["data"]
        latest = dataset["latestVersion"]
        files = tuple(
            HeldFile(
                name=held["dataFile"]["filename"],
                md5=_dataverse_md5(held["dataFile"]),
                size=int(held["dataFile"].get("filesize", 0)),
            )
            for held in latest.get("files") or ()
        )
        return Draft(
            doi=doi,
            record_url=f"{self.http.server}/dataset.xhtml?{urlencode({'persistentId': f'doi:{doi}'})}",
            state="published" if latest.get("versionState") == "RELEASED" else "draft",
            files=files,
            handle=str(dataset["id"]),
        )

    def describe(self, draft: Draft, metadata: RecordMetadata) -> None:
        self.http.call(
            "PUT", self._at("/api/datasets/:persistentId/versions/:draft", draft.doi), body=self._version(metadata)
        )

    def upload(self, draft: Draft, name: str, path: Path) -> HeldFile:
        with tempfile.TemporaryDirectory() as staging:
            wrapper = Path(staging) / f"{name}.zip"
            with zipfile.ZipFile(wrapper, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as wrapped:
                wrapped.write(path, name)
            added = self._add(draft, wrapper)
        files = [held["dataFile"] for held in added]
        if len(files) != 1 or files[0]["filename"] != name:
            for held in files:
                self.http.call("DELETE", f"/api/files/{held['id']}")
            names = ", ".join(held["filename"] for held in files)
            raise ArchiveError(
                f"Dataverse kept the bundle as {names}, not as {name}: removed them from the draft",
                category="validation",
            )
        return HeldFile(name=name, md5=_dataverse_md5(files[0]), size=int(files[0].get("filesize", 0)))

    def _add(self, draft: Draft, path: Path) -> list[dict[str, Any]]:
        boundary = uuid.uuid4().hex
        description = json.dumps({"description": "The REE's bundle: load it with `ree load-ree-bundle`."})
        head = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="jsonData"\r\n\r\n{description}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
            "Content-Type: application/zip\r\n\r\n"
        ).encode()
        tail = f"\r\n--{boundary}--\r\n".encode()

        def body() -> Iterator[bytes]:
            yield head
            yield from _streamed(path)
            yield tail

        added = self.http.call(
            "POST",
            self._at("/api/datasets/:persistentId/add", draft.doi),
            data=body(),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(head) + path.stat().st_size + len(tail)),
            },
        )
        return list(added["data"]["files"])

    def remove(self, draft: Draft, name: str) -> None:
        dataset = self.http.call("GET", self._at("/api/datasets/:persistentId/versions/:draft/files", draft.doi))
        for held in dataset["data"]:
            if held["dataFile"]["filename"] == name:
                self.http.call("DELETE", f"/api/files/{held['dataFile']['id']}")

    def publish(self, draft: Draft) -> None:
        self.http.call("POST", self._at("/api/datasets/:persistentId/actions/:publish", draft.doi, type="major"))

    def _at(self, path: str, doi: Doi, **query: str) -> str:
        return f"{path}?{urlencode({'persistentId': f'doi:{doi}', **query})}"

    def _license(self, spdx: SpdxLicenseId) -> dict[str, str]:
        offered = self.http.call("GET", "/api/licenses")["data"]
        wanted = _comparable(str(spdx))
        for license_ in offered:
            named = license_.get("rightsIdentifier") == str(spdx) or _comparable(license_["name"]) == wanted
            if license_.get("active", True) and named:
                return {"name": license_["name"], "uri": license_["uri"]}
        names = ", ".join(license_["name"] for license_ in offered)
        raise ArchiveError(f"this Dataverse offers no license {spdx}: it offers {names}", category="precondition")

    def _version(self, metadata: RecordMetadata) -> dict[str, Any]:
        if not self.target.contact_email:
            raise ArchiveError("a Dataverse dataset names a --contact-email", category="validation")
        authors = []
        for person in metadata.creators:
            author: dict[str, Any] = {"authorName": _primitive("authorName", person.name)}
            if person.affiliation_name:
                author["authorAffiliation"] = _primitive("authorAffiliation", person.affiliation_name)
            if orcid := _orcid(person.identifier):
                author["authorIdentifierScheme"] = _vocabulary("authorIdentifierScheme", "ORCID")
                author["authorIdentifier"] = _primitive("authorIdentifier", orcid)
            authors.append(author)
        fields: list[dict[str, Any]] = [
            _primitive("title", metadata.title),
            _compound("author", authors),
            _compound(
                "datasetContact",
                [{"datasetContactEmail": _primitive("datasetContactEmail", self.target.contact_email)}],
            ),
            _compound(
                "dsDescription", [{"dsDescriptionValue": _primitive("dsDescriptionValue", metadata.description)}]
            ),
            {
                "typeName": "subject",
                "multiple": True,
                "typeClass": "controlledVocabulary",
                "value": [self.target.subject],
            },
            _primitive("notesText", metadata.notes),
        ]
        if metadata.keywords:
            fields.append(
                _compound("keyword", [{"keywordValue": _primitive("keywordValue", word)} for word in metadata.keywords])
            )
        return {"license": self._license(metadata.license), "metadataBlocks": {"citation": {"fields": fields}}}


def _comparable(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _dataverse_md5(held: dict[str, Any]) -> str:
    checksum = held.get("checksum") or {}
    if checksum.get("type") == "MD5":
        return str(checksum["value"])
    return str(held.get("md5", ""))


def _primitive(name: str, value: str) -> dict[str, Any]:
    return {"typeName": name, "multiple": False, "typeClass": "primitive", "value": value}


def _vocabulary(name: str, value: str) -> dict[str, Any]:
    return {"typeName": name, "multiple": False, "typeClass": "controlledVocabulary", "value": value}


def _compound(name: str, values: list[dict[str, Any]]) -> dict[str, Any]:
    return {"typeName": name, "multiple": True, "typeClass": "compound", "value": values}


_SETTLE_SECONDS = 120.0
_SETTLE_EVERY = 2.0


def _settled(client: ArchiveClient, doi: Doi, settle: Callable[[float], None]) -> Draft:
    waited = 0.0
    observed = client.find(doi)
    while observed.state != "published" and waited < _SETTLE_SECONDS:
        settle(_SETTLE_EVERY)
        waited += _SETTLE_EVERY
        observed = client.find(doi)
    return observed


def reserve_doi(client: ArchiveClient, definition: ReeDefinition) -> Draft:
    return client.reserve(record_metadata(definition, None))


def bundle_name(ree_digest: Digest) -> str:
    return f"ree-{str(ree_digest).removeprefix('sha256:')[:16]}.zip"


def deposit_bundle(
    client: ArchiveClient,
    archive: Archive,
    ree: Ree,
    bundle: Path,
    *,
    doi: Doi | None,
    publish: bool,
    say: Callable[[str], None],
    settle: Callable[[float], None] = time.sleep,
) -> Deposit:
    if ree.seal is None:
        raise ArchiveError("only a sealed REE is deposited: run `ree seal-ree` first", category="precondition")
    declared = ree.subject.definition.catalog.doi
    if declared is not None and doi is not None and doi != declared:
        raise ArchiveError(f"the REE declares the DOI {declared}, not {doi}", category="precondition")
    metadata = record_metadata(ree.subject.definition, ree.seal.ree_digest)
    named = doi or declared
    if named is None:
        draft = client.reserve(metadata)
        say(f"{archive} opened a draft for the REE: {draft.doi}, {draft.record_url}")
    else:
        draft = client.find(named)
    name = bundle_name(ree.seal.ree_digest)
    held = next((item for item in draft.files if item.name == name), None)
    uploaded = False
    if draft.state == "published":
        if held is None:
            raise ArchiveError(f"{draft.doi} is published already, without this REE's bundle", category="precondition")
        say(f"{draft.doi} is published already, with this REE's bundle: nothing to do")
    else:
        client.describe(draft, metadata)
        if held is None:
            ours = file_md5(bundle)
            arrived = client.upload(draft, name, bundle)
            if arrived.md5 != ours:
                client.remove(draft, name)
                raise ArchiveError(
                    f"{archive} holds {name} with MD5 {arrived.md5}, not the {ours} sent: removed it from the draft",
                    category="unavailable",
                )
            uploaded = True
        else:
            say(f"the draft {draft.doi} holds this REE's bundle already, as {name}: not uploading it again")
        if publish:
            client.publish(draft)
    observed = _settled(client, draft.doi, settle) if publish else client.find(draft.doi)
    if publish and observed.state != "published":
        say(f"{archive} has not finished publishing {draft.doi} yet: deposit again with --publish to see it")
    kept = next((item for item in observed.files if item.name == name), None)
    if kept is None:
        raise ArchiveError(f"{draft.doi} does not hold {name} after the deposit", category="unavailable")
    return Deposit(
        archive=archive,
        doi=observed.doi,
        record_url=observed.record_url,
        ree_digest=ree.seal.ree_digest,
        link="declared" if declared == observed.doi else "archive_only",
        file_name=name,
        size=kept.size,
        md5=kept.md5,
        uploaded=uploaded,
        state=observed.state,
    )

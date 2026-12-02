from __future__ import annotations

import hashlib
import io
import json
import re
import threading
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal
from urllib.parse import parse_qs, unquote, urlsplit

ARCHIVE_TOKEN = "an-archive-token-that-never-reaches-the-ree"  # noqa: S105
LICENSES = [
    {"name": "CC0 1.0", "uri": "http://creativecommons.org/publicdomain/zero/1.0", "active": True},
    {"name": "CC BY 4.0", "uri": "http://creativecommons.org/licenses/by/4.0", "active": True},
]
_DATAVERSE_REQUIRED = ("title", "author", "datasetContact", "dsDescription", "subject")
_INVENIO_REQUIRED = ("resource_type", "title", "publication_date", "creators", "publisher")
_INVENIO_RIGHTS = {"cc0-1.0", "cc-by-4.0", "mit"}


@dataclass
class Held:
    id: int
    name: str
    content: bytes

    @property
    def md5(self) -> str:
        return hashlib.md5(self.content, usedforsecurity=False).hexdigest()


@dataclass
class Record:
    id: int
    archive: Literal["zenodo", "dataverse"]
    doi: str
    metadata: dict[str, Any]
    files: list[Held] = field(default_factory=list)
    pending: dict[str, bytes] = field(default_factory=dict)
    published: bool = False
    publishing: bool = False
    _looks_while_publishing: int = 0

    def publishing_seen_once(self) -> bool:
        if not self.publishing:
            return False
        self._looks_while_publishing += 1
        if self._looks_while_publishing > 1:
            self.publishing = False
            return False
        return True


@dataclass
class FakeArchive:
    url: str = ""
    records: dict[int, Record] = field(default_factory=dict)
    uploads: int = 0
    corrupt_uploads: bool = False
    unpack_zips: bool = False
    _next: int = 100

    def new_id(self) -> int:
        self._next += 1
        return self._next

    def by_doi(self, doi: str) -> Record | None:
        return next(
            (record for record in self.records.values() if record.archive == "dataverse" and record.doi == doi), None
        )

    def held(self, content: bytes, name: str) -> Held:
        self.uploads += 1
        return Held(self.new_id(), name, b"corrupted" if self.corrupt_uploads else content)


class _Handler(BaseHTTPRequestHandler):
    archive: FakeArchive

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        self._serve("GET")

    def do_POST(self) -> None:
        self._serve("POST")

    def do_PUT(self) -> None:
        self._serve("PUT")

    def do_DELETE(self) -> None:
        self._serve("DELETE")

    def _serve(self, method: str) -> None:
        split = urlsplit(self.path)
        path, query = unquote(split.path), {key: values[0] for key, values in parse_qs(split.query).items()}
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        if path.startswith("/zenodo/"):
            if self.headers.get("Authorization") != f"Bearer {ARCHIVE_TOKEN}":
                return self._answer(401, {"message": "no such token"})
            return self._zenodo(method, path.removeprefix("/zenodo"), body)
        if self.headers.get("X-Dataverse-key") != ARCHIVE_TOKEN:
            return self._answer(401, {"status": "ERROR", "message": "Bad API key"})
        return self._dataverse(method, path.removeprefix("/dataverse"), query, body)

    def _answer(self, status: int, payload: Any) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _zenodo(self, method: str, path: str, body: bytes) -> None:
        archive = self.archive
        if method == "POST" and path == "/api/records":
            record = json.loads(body)
            if refusal := _invenio_refusal(record["metadata"]):
                return self._answer(400, {"status": 400, "message": refusal})
            identifier = archive.new_id()
            archive.records[identifier] = Record(identifier, "zenodo", "", record["metadata"])
            return self._answer(201, self._invenio(archive.records[identifier]))
        found = re.fullmatch(r"/api/records/(\d+)(/draft)?(/.*)?", path)
        if found is None or getattr(archive.records.get(int(found.group(1))), "archive", None) != "zenodo":
            return self._answer(404, {"status": 404, "message": "The persistent identifier does not exist."})
        record, draft, rest = archive.records[int(found.group(1))], bool(found.group(2)), found.group(3) or ""
        if draft and record.published:
            return self._answer(404, {"status": 404, "message": "The persistent identifier does not exist."})
        if not draft and not record.published:
            return self._answer(404, {"status": 404, "message": "The persistent identifier does not exist."})
        if method == "GET" and not rest:
            return self._answer(200, self._invenio(record))
        if method == "PUT" and not rest:
            metadata = json.loads(body)["metadata"]
            if refusal := _invenio_refusal(metadata):
                return self._answer(400, {"status": 400, "message": refusal})
            record.metadata = metadata
            return self._answer(200, self._invenio(record))
        if method == "POST" and rest == "/pids/doi":
            if record.doi:
                return self._answer(400, {"status": 400, "message": "A PID already exists for type doi"})
            record.doi = f"10.5072/zenodo.{record.id}"
            return self._answer(201, self._invenio(record))
        if method == "GET" and rest == "/files":
            return self._answer(200, {"entries": self._entries(record)})
        if method == "POST" and rest == "/files":
            for entry in json.loads(body):
                if entry["key"] in record.pending or any(item.name == entry["key"] for item in record.files):
                    refusal = f"File with key {entry['key']} already exists."
                    return self._answer(400, {"status": 400, "message": refusal})
                record.pending[entry["key"]] = b""
            return self._answer(201, {"entries": self._entries(record)})
        if found := re.fullmatch(r"/files/([^/]+)(/content|/commit)?", rest):
            key, step = found.group(1), found.group(2)
            if method == "PUT" and step == "/content" and key in record.pending:
                record.pending[key] = body
                return self._answer(200, {"key": key, "status": "pending"})
            if method == "POST" and step == "/commit" and key in record.pending:
                held = archive.held(record.pending.pop(key), key)
                record.files.append(held)
                return self._answer(200, self._entry(held))
            if method == "DELETE" and step is None:
                if key not in record.pending and all(item.name != key for item in record.files):
                    return self._answer(404, {"status": 404, "message": "Not found."})
                record.pending.pop(key, None)
                record.files = [item for item in record.files if item.name != key]
                return self._answer(204, None)
        if method == "POST" and rest == "/actions/publish":
            if not record.doi or not record.files:
                return self._answer(400, {"status": 400, "message": "A validation error occurred."})
            record.published = True
            return self._answer(202, self._invenio(record))
        return self._answer(404, {"status": 404, "message": f"no {method} {path}"})

    def _invenio(self, record: Record) -> dict[str, Any]:
        server = f"{self.archive.url}/zenodo"
        page = f"{server}/records/{record.id}" if record.published else f"{server}/uploads/{record.id}"
        return {
            "id": str(record.id),
            "is_published": record.published,
            "pids": {"doi": {"identifier": record.doi, "provider": "datacite"}} if record.doi else {},
            "metadata": record.metadata,
            "links": {"self_html": page},
        }

    def _entries(self, record: Record) -> list[dict[str, Any]]:
        pending = [{"key": key, "status": "pending"} for key in record.pending]
        return [self._entry(item) for item in record.files] + pending

    @staticmethod
    def _entry(item: Held) -> dict[str, Any]:
        return {"key": item.name, "status": "completed", "size": len(item.content), "checksum": f"md5:{item.md5}"}

    def _dataverse(self, method: str, path: str, query: dict[str, str], body: bytes) -> None:
        archive = self.archive
        if method == "GET" and path == "/api/licenses":
            return self._answer(200, {"status": "OK", "data": LICENSES})
        if method == "POST" and (found := re.fullmatch(r"/api/dataverses/([^/]+)/datasets", path)):
            version = json.loads(body)["datasetVersion"]
            if refusal := _dataverse_refusal(version):
                return self._answer(400, {"status": "ERROR", "message": refusal})
            identifier = archive.new_id()
            archive.records[identifier] = Record(
                identifier, "dataverse", f"10.5072/FK2/{found.group(1).upper()}{identifier}", version
            )
            return self._answer(
                201,
                {"status": "OK", "data": {"id": identifier, "persistentId": f"doi:{archive.records[identifier].doi}"}},
            )
        if method == "DELETE" and (gone := re.fullmatch(r"/api/files/(\d+)", path)):
            for each in archive.records.values():
                each.files = [item for item in each.files if item.id != int(gone.group(1))]
            return self._answer(200, {"status": "OK"})
        record = archive.by_doi(query.get("persistentId", "").removeprefix("doi:"))
        if record is None:
            return self._answer(404, {"status": "ERROR", "message": "Dataset not found"})
        if method == "GET" and path == "/api/datasets/:persistentId/":
            record.published = record.published or record.publishing
            state = "RELEASED" if record.published and not record.publishing_seen_once() else "DRAFT"
            return self._answer(
                200,
                {
                    "status": "OK",
                    "data": {"id": record.id, "latestVersion": {"versionState": state, "files": self._files(record)}},
                },
            )
        if method == "GET" and path == "/api/datasets/:persistentId/versions/:draft/files":
            return self._answer(200, {"status": "OK", "data": self._files(record)})
        if method == "PUT" and path == "/api/datasets/:persistentId/versions/:draft":
            version = json.loads(body)
            if refusal := _dataverse_refusal(version):
                return self._answer(400, {"status": "ERROR", "message": refusal})
            record.metadata = version
            return self._answer(200, {"status": "OK"})
        if method == "POST" and path == "/api/datasets/:persistentId/add":
            name, content = _multipart_file(body, self.headers["Content-Type"])
            if zipfile.is_zipfile(io.BytesIO(content)):
                with zipfile.ZipFile(io.BytesIO(content)) as unpacked:
                    members = [(member, unpacked.read(member)) for member in unpacked.namelist()]
                if archive.unpack_zips:
                    with zipfile.ZipFile(io.BytesIO(members[0][1])) as inner:
                        members = [(member, inner.read(member)) for member in inner.namelist()]
                added = [archive.held(member_content, member) for member, member_content in members]
            else:
                added = [archive.held(content, name)]
            record.files += added
            return self._answer(200, {"status": "OK", "data": {"files": [self._file(item) for item in added]}})
        if method == "POST" and path == "/api/datasets/:persistentId/actions/:publish":
            record.publishing = True
            return self._answer(200, {"status": "OK"})
        return self._answer(404, {"status": "ERROR", "message": f"no {method} {path}"})

    def _files(self, record: Record) -> list[dict[str, Any]]:
        return [self._file(item) for item in record.files]

    @staticmethod
    def _file(item: Held) -> dict[str, Any]:
        return {
            "label": item.name,
            "dataFile": {
                "id": item.id,
                "filename": item.name,
                "filesize": len(item.content),
                "checksum": {"type": "MD5", "value": item.md5},
            },
        }


def _invenio_refusal(metadata: dict[str, Any]) -> str | None:
    if missing := [name for name in _INVENIO_REQUIRED if not metadata.get(name)]:
        return f"Missing data for required field {missing}."
    if any("family_name" not in creator["person_or_org"] for creator in metadata["creators"]):
        return "Family name must be filled."
    if any(right["id"] not in _INVENIO_RIGHTS for right in metadata.get("rights", ())):
        return "Invalid value for rights."
    return None


def _dataverse_refusal(version: dict[str, Any]) -> str | None:
    fields = {each["typeName"] for each in version["metadataBlocks"]["citation"]["fields"]}
    if missing := [name for name in _DATAVERSE_REQUIRED if name not in fields]:
        return f"missing {missing}"
    if version.get("license", {}).get("name") not in {license_["name"] for license_ in LICENSES}:
        return "no such license"
    return None


def _multipart_file(body: bytes, content_type: str) -> tuple[str, bytes]:
    boundary = content_type.split("boundary=")[1].encode()
    for part in body.split(b"--" + boundary):
        head, _, content = part.partition(b"\r\n\r\n")
        if found := re.search(rb'name="file"; filename="([^"]+)"', head):
            return found.group(1).decode(), content.removesuffix(b"\r\n")
    raise AssertionError("no file in the upload")


@contextmanager
def fake_archive() -> Iterator[FakeArchive]:
    archive = FakeArchive()
    handler = type("Handler", (_Handler,), {"archive": archive})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    archive.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield archive
    finally:
        server.shutdown()
        server.server_close()

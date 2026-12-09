from __future__ import annotations

import argparse
import difflib
import html
import json
import os
import subprocess
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from repo2ree_testbed.cli_session import SESSION, CliCommand, FileEdited, SessionEntry, UpstreamPublished, read_session

DOCUMENTS = ("ree.json", "review.json")
HISTORY = "refs/heads/ree-history"
VALUE_WIDTH = 120


@dataclass(frozen=True)
class File:
    blob: str
    size: int


@dataclass(frozen=True)
class Commit:
    ree: str
    scope: str
    commit: str
    operation: str
    run_id: str | None
    outcome: str | None
    files: dict[str, File]
    document: str | None
    document_path: str | None


@dataclass(frozen=True)
class Change:
    commit: Commit
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[str, ...]
    fields: tuple[tuple[str, str, str], ...]

    @property
    def unchanged(self) -> bool:
        return not (self.added or self.removed or self.changed)


@dataclass
class Step:
    entry: SessionEntry
    changes: list[Change] = field(default_factory=list)

    @property
    def command(self) -> CliCommand | None:
        return self.entry if isinstance(self.entry, CliCommand) else None


def _git(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "--git-dir", str(repository / ".git"), *args], check=True, capture_output=True, text=True
    ).stdout


def histories(dossier: Path) -> Iterator[tuple[str, str, Path]]:
    for root in sorted((dossier / "rees").glob("*/ree")):
        if (root / ".git").is_dir():
            yield root.parent.name, "", root
        for review in sorted((root / "reviews").glob("*")):
            if (review / ".git").is_dir():
                yield root.parent.name, f"reviews/{review.name}/", review


def commits(ree: str, scope: str, repository: Path) -> list[Commit]:
    listed = _git(repository, "log", "--reverse", "--format=%H%x1f%B%x1e", HISTORY)
    found = []
    for entry in listed.split("\x1e"):
        if not entry.strip():
            continue
        commit, _, message = entry.strip().partition("\x1f")
        subject, _, body = message.partition("\n\n")
        metadata = _metadata(body)
        record = metadata.record or _Record()
        files = _files(repository, commit)
        path = next((name for name in DOCUMENTS if name in files), None)
        found.append(
            Commit(
                ree=ree,
                scope=scope,
                commit=commit,
                operation=record.command.operation or subject.strip(),
                run_id=metadata.run_id or record.run_id,
                outcome=metadata.outcome or record.operation_status,
                files=files,
                document=_git(repository, "show", f"{commit}:{path}") if path else None,
                document_path=path,
            )
        )
    return found


class _Read(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _Command(_Read):
    operation: str = ""


class _Record(_Read):
    run_id: str | None = None
    operation_status: str | None = None
    command: _Command = _Command()


class _Metadata(_Read):
    run_id: str | None = None
    outcome: str | None = None
    record: _Record | None = None


def _metadata(body: str) -> _Metadata:
    try:
        return _Metadata.model_validate_json(body)
    except ValidationError:
        return _Metadata()


def _files(repository: Path, commit: str) -> dict[str, File]:
    files = {}
    for line in _git(repository, "ls-tree", "-r", "-l", commit).splitlines():
        meta, _, path = line.partition("\t")
        _mode, _kind, blob, size = meta.split()
        files[path] = File(blob, int(size) if size.isdigit() else 0)
    return files


def changes(found: list[Commit]) -> list[Change]:
    result = []
    before: Commit | None = None
    for commit in found:
        old = before.files if before else {}
        new = commit.files
        result.append(
            Change(
                commit=commit,
                added=tuple(sorted(set(new) - set(old))),
                removed=tuple(sorted(set(old) - set(new))),
                changed=tuple(sorted(path for path in set(old) & set(new) if old[path].blob != new[path].blob)),
                fields=tuple(_fields(before.document if before else None, commit.document)),
            )
        )
        before = commit
    return result


def _fields(before: str | None, after: str | None) -> Iterator[tuple[str, str, str]]:
    old = dict(_flatten(_parsed(before)))
    new = dict(_flatten(_parsed(after)))
    for path in sorted(set(old) | set(new)):
        if old.get(path) != new.get(path):
            yield path, old.get(path, "—"), new.get(path, "—")


def _parsed(document: str | None) -> Any:
    try:
        return json.loads(document) if document else None
    except ValueError:
        return None


def _flatten(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, Mapping):
        if not value and path:
            yield path, "{}"
        for key, item in value.items():
            yield from _flatten(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        if not value and path:
            yield path, "[]"
        for index, item in enumerate(value):
            yield from _flatten(item, f"{path}[{index}]")
    else:
        text = json.dumps(value)
        yield path, text if len(text) <= VALUE_WIDTH else text[: VALUE_WIDTH - 1] + "…"


def _commit_of(command: CliCommand) -> str | None:
    history = (command.result or {}).get("history")
    commit = history.get("after_snapshot_id") if isinstance(history, dict) else None
    return commit if isinstance(commit, str) else None


def steps(
    session: tuple[SessionEntry, ...], held_in: Iterable[tuple[str, str, Path]]
) -> tuple[list[Step], list[Change]]:
    found = [Step(entry) for entry in session]
    ran = [(step, command) for step in found if (command := step.command) is not None]
    by_run = {command.run_id: step for step, command in ran if command.run_id}
    by_commit = {commit: step for step, command in ran if (commit := _commit_of(command))}
    unmatched: list[Change] = []
    for ree, scope, repository in held_in:
        held = changes(commits(ree, scope, repository))
        pending: list[Change] = []
        for change in held:
            run = change.commit.run_id
            step = by_run.get(run) or by_run.get(run.rsplit(".", 1)[0]) if run else None
            step = step or by_commit.get(change.commit.commit)
            if step is None and change.commit.operation == "initialize_ree":
                step = next(
                    (s for s, command in ran if command.ree == ree and command.words[:1] == ("initialize-ree",)), None
                )
            if step is None:
                pending.append(change)
                continue
            step.changes += [*pending, change]
            pending = []
        unmatched += pending
    return found, unmatched


STYLE = """
body{font:14px/1.5 system-ui,sans-serif;margin:0;color:#0f172a;background:#f8fafc}
main{max-width:1100px;margin:0 auto;padding:24px}
h1{font-size:20px;margin:0 0 4px}
table.about{border-collapse:collapse;margin:8px 0}
table.about th{text-align:left;padding:2px 12px 2px 0;color:#64748b;font-weight:500}
table.about td{padding:2px 0}
video.session{display:block;max-width:100%;margin:12px 0;border-radius:8px;background:#0f172a}
.muted{color:#64748b}
.step{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:12px 16px;margin:12px 0}
.step.read{background:#f8fafc;padding:6px 16px}
.cmd{font:13px ui-monospace,Menlo,monospace;white-space:pre-wrap;word-break:break-all}
.badge{display:inline-block;font-size:11px;padding:1px 8px;border-radius:999px;margin-left:6px}
.succeeded{background:#dcfce7;color:#166534}.failed{background:#fee2e2;color:#991b1b}
.canceled,.other{background:#fef3c7;color:#92400e}
.ree{font-size:11px;color:#475569;background:#e2e8f0;border-radius:4px;padding:1px 6px}
details{margin:6px 0}summary{cursor:pointer;color:#475569;font-size:13px}
pre{background:#f1f5f9;border-radius:6px;padding:8px;overflow:auto;font-size:12px;max-height:420px}
table{border-collapse:collapse;font-size:12px;margin:4px 0;width:100%}
td{border-top:1px solid #e2e8f0;padding:2px 8px;vertical-align:top}
td.path{font-family:ui-monospace,Menlo,monospace;word-break:break-all}
.add{color:#166534}.del{color:#991b1b}.mod{color:#92400e}
.attempt{border-left:3px solid #94a3b8;padding-left:10px;margin:8px 0}
.aside{color:#64748b;font-size:12px;margin:8px 0 -4px 0}
.edit{border-left:3px solid #6366f1}
"""


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _badge(status: str) -> str:
    tone = status if status in ("succeeded", "failed", "canceled") else "other"
    return f'<span class="badge {tone}">{_esc(status)}</span>'


def _tree(files: Mapping[str, File]) -> str:
    return "\n".join(f"{file.size:>10}  {path}" for path, file in sorted(files.items()))


def _change(change: Change) -> str:
    commit = change.commit
    where = f"{commit.ree}/{commit.scope}" if commit.scope else commit.ree
    head = (
        f"<div><b>{_esc(commit.operation)}</b> {_badge(commit.outcome or 'recorded')} "
        f'<span class="muted">commit <code>{commit.commit[:10]}</code> in {_esc(where)}</span></div>'
    )
    if change.unchanged:
        return f'<div class="attempt">{head}<div class="muted">the REE did not change</div></div>'
    rows = [
        *(f'<tr><td class="add">+</td><td class="path">{_esc(p)}</td></tr>' for p in change.added),
        *(f'<tr><td class="del">&minus;</td><td class="path">{_esc(p)}</td></tr>' for p in change.removed),
        *(f'<tr><td class="mod">~</td><td class="path">{_esc(p)}</td></tr>' for p in change.changed),
    ]
    files = f"<table>{''.join(rows)}</table>"
    fields = ""
    if change.fields:
        shown = "".join(
            f'<tr><td class="path">{_esc(path)}</td><td class="del">{_esc(before)}</td>'
            f'<td class="add">{_esc(after)}</td></tr>'
            for path, before, after in change.fields
        )
        fields = (
            f"<details><summary>{len(change.fields)} changed in {_esc(commit.document_path)}</summary>"
            f"<table>{shown}</table></details>"
        )
    document = (
        f"<details><summary>{_esc(commit.document_path)} after it</summary><pre>{_esc(_pretty(commit.document))}</pre>"
        "</details>"
        if commit.document
        else ""
    )
    tree = (
        f"<details><summary>the file tree after it ({len(commit.files)} files)</summary>"
        f"<pre>{_esc(_tree(commit.files))}</pre></details>"
    )
    return f'<div class="attempt">{head}{files}{fields}{document}{tree}</div>'


def _pretty(document: str | None) -> str:
    parsed = _parsed(document)
    return json.dumps(parsed, indent=2) if parsed is not None else (document or "")


def _took(command: CliCommand, before: str = "") -> str:
    return "" if command.duration is None else f"{before}{command.duration:.1f} s"


def _diff(edited: FileEdited) -> str:
    before = (edited.before or "").splitlines(keepends=True)
    after = (edited.after or "").splitlines(keepends=True)
    shown = difflib.unified_diff(before, after, f"a/{edited.path}", f"b/{edited.path}")
    lines = []
    for line in shown:
        tone = "add" if line.startswith("+") else "del" if line.startswith("-") else ""
        lines.append(
            f'<span class="{tone}">{_esc(line.rstrip(chr(10)))}</span>' if tone else _esc(line.rstrip(chr(10)))
        )
    return "\n".join(lines)


def _edited(number: int, edited: FileEdited) -> str:
    did = "wrote" if edited.before is None else "deleted" if edited.after is None else "changed"
    return (
        f'<div class="step edit"><div><span class="muted">{number}</span> <span class="ree">{_esc(edited.ree)}</span> '
        f"{did} <code>{_esc(edited.path)}</code> by hand, outside <code>ree</code></div>"
        f"<details><summary>the change</summary><pre>{_diff(edited)}</pre></details></div>"
    )


def _published(number: int, published: UpstreamPublished) -> str:
    releases = ", ".join(published.releases)
    return (
        f'<div class="step read"><span class="muted">{number}</span> upstream of {_esc(published.project)} '
        f"now publishes {_esc(releases)}, outside the REE</div>"
    )


def _aside(command: CliCommand) -> str:
    return (
        f'<div class="aside">for the step, the replay also ran <span class="cmd">ree {_esc(" ".join(command.words))}'
        f"</span> in {_esc(command.ree)}, exit {command.exit}</div>"
    )


def _entry(number: int, step: Step) -> str:
    entry = step.entry
    if isinstance(entry, FileEdited):
        return _edited(number, entry)
    if isinstance(entry, UpstreamPublished):
        return _published(number, entry)
    if entry.aside:
        return _aside(entry) + "".join(_change(change) for change in step.changes)
    return _step(number, step, entry)


def _numbered(found: list[Step]) -> Iterator[tuple[int, Step]]:
    for index, step in enumerate(found, start=1):
        yield (step.entry.step + 1 if step.entry.step is not None else index), step


def _step(number: int, step: Step, command: CliCommand) -> str:
    typed = "ree " + " ".join(command.words)
    status = command.status
    if not step.changes and status == "succeeded":
        return (
            f'<div class="step read"><span class="muted">{number}</span> <span class="cmd">{_esc(typed)}</span> '
            f'<span class="ree">{_esc(command.ree)}</span> <span class="muted">read, changed nothing'
            f"{_took(command, ' · ')}</span></div>"
        )
    parts = [
        (
            f'<div class="step"><div><span class="muted">{number}</span> <span class="cmd">$ {_esc(typed)}</span>'
            f'{_badge(status)} <span class="ree">{_esc(command.ree)}</span> '
            f'<span class="muted">exit {command.exit}{_took(command, " · ")}</span></div>'
        )
    ]
    if command.stdin is not None:
        parts.append(
            f"<details><summary>stdin, {command.stdin_bytes} bytes</summary><pre>{_esc(command.stdin)}</pre></details>"
        )
    if command.result is not None:
        failure = command.result.get("failure")
        if isinstance(failure, dict):
            parts.append(f'<div class="del">{_esc(failure.get("category"))}: {_esc(failure.get("message"))}</div>')
        outputs = command.result.get("outputs")
        if outputs:
            parts.append(
                f"<details><summary>outputs</summary><pre>{_esc(json.dumps(outputs, indent=2))}</pre></details>"
            )
        elif command.result_bytes > len(json.dumps(command.result)):
            parts.append(f'<div class="muted">outputs of {command.result_bytes} bytes, not kept</div>')
    elif command.stdout_bytes:
        parts.append(f'<div class="muted">printed {command.stdout_bytes} bytes</div>')
    if command.log:
        parts.append(
            f"<details><summary>log, {len(command.log)} lines</summary><pre>{_esc(chr(10).join(command.log))}</pre>"
            "</details>"
        )
    parts += [_change(change) for change in step.changes]
    parts.append("</div>")
    return "".join(parts)


def _about(rows: Sequence[tuple[str, str]]) -> str:
    if not rows:
        return ""
    cells = "".join(f"<tr><th>{_esc(label)}</th><td>{_esc(value)}</td></tr>" for label, value in rows)
    return f"<table class='about'>{cells}</table>"


def render(
    name: str,
    found: list[Step],
    unmatched: list[Change],
    about: Sequence[tuple[str, str]] = (),
    video: str | None = None,
) -> str:
    changed = sum(1 for step in found if any(not change.unchanged for change in step.changes))
    commands = sum(1 for step in found if step.command is not None and not step.command.aside)
    edits = sum(1 for step in found if isinstance(step.entry, FileEdited))
    by_hand = f" and {edits} files edited by hand" if edits else ""
    lede = (
        f"{commands} <code>ree</code> commands{by_hand}, in the order they happened; {changed} commands changed an "
        "REE. Each command as the test ran it, what it read and answered, and the REE as it left it: the attempts its "
        "run recorded, the files they added (+), removed (&minus;) and changed (~), the document's changed values, "
        "and the document and file tree after it. An edit by hand shows the file's change; the next command records "
        "it in the REE."
    )
    body = [f"<h1>CLI session</h1><p class='muted'>{_esc(name)}</p>{_about(about)}"]
    if video is not None:
        body.append(f"<video class='session' controls preload='metadata' src='{_esc(video)}'></video>")
    body.append(f"<p>{lede}</p>")
    body += [_entry(number, step) for number, step in _numbered(found)]
    if unmatched:
        body.append("<h2>Commits no command of the session made</h2>")
        body += [_change(change) for change in unmatched]
    return (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>CLI session</title>"
        f"<style>{STYLE}</style></head><body><main>{''.join(body)}</main></body></html>"
    )


def draw(
    evidence: Path,
    output: Path,
    name: str,
    *,
    about: Sequence[tuple[str, str]] = (),
    video: Path | None = None,
) -> bool:
    session = read_session(evidence / "artifacts" / SESSION)
    if not session:
        return False
    found, unmatched = steps(session, histories(evidence / "dossier"))
    output.mkdir(parents=True, exist_ok=True)
    shown = os.path.relpath(video, output) if video is not None and video.is_file() else None
    (output / "index.html").write_text(render(name, found, unmatched, about, shown), encoding="utf-8")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("evidence", type=Path, help="the test's directory in its run")
    parser.add_argument("-o", "--output", type=Path, required=True, help="where to write the session page")
    args = parser.parse_args()
    return 0 if draw(args.evidence, args.output, args.evidence.name) else 1


if __name__ == "__main__":
    raise SystemExit(main())

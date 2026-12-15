from __future__ import annotations

from typing import IO

DIRECTORY = 0o040000
REGULAR = 0o100000
SYMLINK = 0o120000
TRAILER = "TRAILER!!!"


def entry(out: IO[bytes], name: str, *, mode: int, inode: int, uid: int, gid: int, mtime: int, size: int) -> None:
    encoded = name.encode() + b"\0"
    nlink = 2 if mode & 0o170000 == DIRECTORY else 1
    fields = (inode, mode, uid, gid, nlink, mtime, size, 0, 0, 0, 0, len(encoded), 0)
    out.write(b"070701" + b"".join(f"{value:08X}".encode() for value in fields))
    out.write(encoded)
    pad(out)


def file(out: IO[bytes], name: str, data: bytes, *, inode: int, mode: int = 0o644) -> None:
    entry(out, name, mode=REGULAR | mode, inode=inode, uid=0, gid=0, mtime=0, size=len(data))
    out.write(data)
    pad(out)


def directory(out: IO[bytes], name: str, *, inode: int) -> None:
    entry(out, name, mode=DIRECTORY | 0o755, inode=inode, uid=0, gid=0, mtime=0, size=0)


def trailer(out: IO[bytes]) -> None:
    entry(out, TRAILER, mode=0, inode=0, uid=0, gid=0, mtime=0, size=0)
    pad(out, 512)


def pad(out: IO[bytes], boundary: int = 4) -> None:
    out.write(b"\0" * (-out.tell() % boundary))

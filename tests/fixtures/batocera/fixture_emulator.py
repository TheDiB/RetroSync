#!/usr/bin/python3

from __future__ import annotations

import argparse
import re
import os
import stat
import sys
import time

from dataclasses import dataclass
from pathlib import Path



EXIT_OK = 0
EXIT_BLOCKED = 125

HOLD_SECONDS = 180


def emit(message):
    print(message, flush=True)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


@dataclass(frozen=True)
class LockIdentity:
    device: int
    inode: int

    @property
    def kernel_id(self):
        return f"{os.major(self.device):02x}:{os.minor(self.device):02x}:{self.inode}"

    @classmethod
    def from_stat(cls, info):
        return cls(info.st_dev, info.st_ino)


class StrictParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def canonical_uint(value):
    number = int(value)
    if number < 0 or str(number) != value:
        raise ValueError("INVALID_INTEGER_ARGUMENT")
    return number


def canonical_root(value):
    root = Path(value)
    require(root.is_absolute() and str(root) == value
            and root.parent == Path("/run")
            and re.fullmatch(r"retrosync-test\.[A-Za-z0-9_-]+", root.name) is not None
            and root.resolve(strict=True) == root,
            "NONCANONICAL_FIXTURE_DIRECTORY")
    return root


def validate_metadata(info, identity):
    require(
        stat.S_ISREG(info.st_mode),
        "LOCK_NOT_REGULAR",
    )

    require(
        LockIdentity.from_stat(info) == identity,
        "LOCK_IDENTITY_MISMATCH",
    )

    require(
        info.st_uid == 0
        and info.st_gid == 0
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_nlink == 1
        and info.st_size == 0,
        "INVALID_LOCK_METADATA",
    )


def validate_fd(fd, root, identity):
    require(fd >= 3, "INVALID_FD")

    validate_metadata(os.fstat(fd), identity)
    validate_metadata((root / "execution.lock").lstat(), identity)

    require(
        os.get_inheritable(fd),
        "FD_NOT_INHERITABLE",
    )

    fdinfo = Path(
        f"/proc/self/fdinfo/{fd}"
    ).read_text()

    require(
        any(
            line.startswith("lock:")
            and "FLOCK" in line.split()
            and "WRITE" in line.split()
            and identity.kernel_id in line.split()
            for line in fdinfo.splitlines()
        ),
        "INHERITED_FLOCK_NOT_FOUND",
    )


def main():
    try:
        require(
            os.getuid() == os.geteuid() == 0,
            "ROOT_REQUIRED",
        )

        require(
            sys.flags.isolated == 1
            and sys.flags.no_user_site == 1
            and sys.dont_write_bytecode,
            "UNSAFE_PYTHON_RUNTIME",
        )

        parser = StrictParser(allow_abbrev=False)
        parser.add_argument("mode", choices=["child"])
        parser.add_argument("--root", required=True)
        parser.add_argument("--fd", required=True, type=canonical_uint)
        parser.add_argument("--lock-device", required=True, type=canonical_uint)
        parser.add_argument("--lock-inode", required=True, type=canonical_uint)
        args = parser.parse_args()
        root = canonical_root(args.root)
        identity = LockIdentity(args.lock_device, args.lock_inode)
        fd = args.fd
        validate_fd(fd, root, identity)

        emit("FIXTURE EMULATOR READY")
        emit(f"Child PID: {os.getpid()}")
        emit(f"Child PPID: {os.getppid()}")
        emit(f"Child FD: {fd}")
        emit("CHILD FLOCK VERIFIED")

        try:
            time.sleep(HOLD_SECONDS)
            validate_fd(fd, root, identity)
        finally:
            os.close(fd)

        return EXIT_OK

    except KeyboardInterrupt:
        return 130

    except Exception as exc:
        emit(
            f"BLOCKED: {type(exc).__name__}: {exc}"
        )
        return EXIT_BLOCKED


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/python3

from __future__ import annotations

import asyncio
import errno
import fcntl
import hashlib
import inspect
import logging
import argparse
import re
import os
import shutil
import stat
import subprocess
import sys
import types

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


LOCK_NAME = "execution.lock"
CHILD_HASH = "543d47761a0c51cd0d8b2727823e6f9bbffe5be0ff114cac4f73d524129ff6cf"

PYROOT = Path("/usr/lib/python3.14/site-packages")

FINGERPRINTS = {
    Path("/usr/bin/batocera-launch"):
        "a8069ce812ce4552f166c3bb16819c2607f2c6dfecc0a739dd2c036d4dfb1c8a",

    PYROOT / "batocera_launch/command.py":
        "0dd49a5ca591a20b4d29da8c02f2a99baa11c2663d9f0572f5cf1cd3d030353d",

    PYROOT / "batocera_launch/cli/main.py":
        "9faaf0dfff141553f79fb82d9eebf06fba4a591ae4cdb1cc9dc88533b686b1ed",

    PYROOT / "batocera_launch/launch.py":
        "06a13bf6b5f3a0f433e18593b7ce21ec5dc4643cbebc72a684b134306a7d8147",

    PYROOT / "batocera_launch/cli/arguments.py":
        "94f93c03ae895d29ae896e91258f26536f500b3243ad75678be73d2be898dbbf",

    PYROOT / "batocera_launch/profiler.py":
        "9885e32653cdf87e87a5265d7fcf9bce264ac8a46a34b98b8727ff6e5a80e8a8",

    PYROOT / "batocera_launch/logging.py":
        "ac551abcf5419c6c16cf6e19db92abefffe3e5f04e69ae6a21bf1b00bb347a94",

    PYROOT / "batocera_launch/emulator.py":
        "3bfdeaf1ded8e6c747fa3828cbbfbc539695fd76168c7f05cfea5fea8341304e",

    PYROOT / "batocera_launch_libretro/emulator.py":
        "8f9448aebedd8b21add1c696b7f9715d9f16413d5af92f461831a0a732eaa772",
}

EXIT_OK = 0
EXIT_DEFERRED = 75
EXIT_BLOCKED = 125
EXIT_INTERRUPTED = 130


class BlockedError(RuntimeError):
    pass


class DeferredError(RuntimeError):
    pass


def emit(message):
    print(message, flush=True)


def require(condition, message):
    if not condition:
        raise BlockedError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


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


@dataclass(frozen=True)
class FixtureConfig:
    root: Path
    directory_identity: LockIdentity
    identity: LockIdentity

    @property
    def lock_path(self):
        return self.root / LOCK_NAME

    @property
    def child(self):
        return self.root / "fixture_emulator.py"

    def child_args(self, fd):
        return ("/usr/bin/python3", "-I", "-B", str(self.child), "child",
                "--root", str(self.root), "--fd", str(fd),
                "--lock-device", str(self.identity.device),
                "--lock-inode", str(self.identity.inode))


def validate_root(info):
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == 0
        and info.st_gid == 0
        and stat.S_IMODE(info.st_mode) == 0o700,
        "INVALID_FIXTURE_DIRECTORY",
    )


def validate_lock(info, identity):
    require(
        stat.S_ISREG(info.st_mode)
        and LockIdentity.from_stat(info) == identity
        and info.st_uid == 0
        and info.st_gid == 0
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_nlink == 1
        and info.st_size == 0,
        "INVALID_LOCK_METADATA",
    )


def validate_child(config):
    info = config.child.lstat()

    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == 0
        and info.st_gid == 0
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_nlink == 1,
        "INVALID_CHILD_METADATA",
    )

    require(
        digest(config.child) == CHILD_HASH,
        "CHILD_HASH_MISMATCH",
    )


def validate_runtime(root_value):
    require(
        os.getuid() == os.geteuid() == 0,
        "ROOT_REQUIRED",
    )

    require(
        sys.version_info[:3] == (3, 14, 5),
        "UNSUPPORTED_PYTHON_VERSION",
    )

    require(
        sys.flags.isolated == 1
        and sys.flags.no_user_site == 1
        and sys.dont_write_bytecode,
        "UNSAFE_PYTHON_RUNTIME",
    )

    root = canonical_root(root_value)
    directory = root.lstat()
    validate_root(directory)
    lock_info = (root / LOCK_NAME).lstat()
    identity = LockIdentity.from_stat(lock_info)
    validate_lock(lock_info, identity)
    require(identity.device == directory.st_dev, "LOCK_DEVICE_MISMATCH")
    config = FixtureConfig(root, LockIdentity.from_stat(directory), identity)
    launcher = root / "batocera_launcher_integrated.py"
    info = launcher.lstat()
    require(Path(__file__).resolve(strict=True) == launcher
            and stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
            "INVALID_LAUNCHER_METADATA")

    findmnt = shutil.which(
        "findmnt",
        path="/usr/bin:/bin",
    )

    require(
        findmnt is not None,
        "FINDMNT_NOT_FOUND",
    )

    fs = subprocess.check_output(
        [
            findmnt,
            "-n",
            "-o",
            "FSTYPE",
            "-T",
            str(root),
        ],
        text=True,
    ).strip()

    require(fs == "tmpfs", "FIXTURE_NOT_TMPFS")

    require(not any(line.split()[4] == str(config.lock_path)
                    for line in Path("/proc/self/mountinfo").read_text().splitlines()),
            "LOCK_IS_MOUNTPOINT")
    emit("Runtime: PASS")
    return config


def validate_compatibility(config):
    version = Path(
        "/usr/share/batocera/batocera.version"
    ).read_text().strip()

    require(
        version == "44 2026/11/16 12:25",
        "UNSUPPORTED_BATOCERA_VERSION",
    )

    for path, expected in FINGERPRINTS.items():
        require(
            digest(path) == expected,
            f"NATIVE_HASH_MISMATCH: {path}",
        )

        emit(f"Fingerprint: PASS {path}")

    import uvloop

    require(
        uvloop.__version__ == "0.22.1",
        "UNSUPPORTED_UVLOOP_VERSION",
    )

    validate_child(config)

    emit("Child fingerprint: PASS")
    emit("Compatibility: PASS")


class ExecutionLock:

    def __init__(self, config):
        self.config = config
        self.dirfd = None
        self.fd = None

    def __enter__(self):
        try:
            self.dirfd = os.open(
                self.config.root,
                os.O_RDONLY
                | os.O_DIRECTORY
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
            )

            validate_root(os.fstat(self.dirfd))
            require(LockIdentity.from_stat(os.fstat(self.dirfd)) == self.config.directory_identity, "FIXTURE_DIRECTORY_CHANGED")

            self.fd = os.open(
                LOCK_NAME,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
                dir_fd=self.dirfd,
            )

            validate_lock(os.fstat(self.fd), self.config.identity)

            try:
                fcntl.flock(
                    self.fd,
                    fcntl.LOCK_EX | fcntl.LOCK_NB,
                )

            except OSError as exc:
                if exc.errno in (
                    errno.EACCES,
                    errno.EAGAIN,
                ):
                    raise DeferredError(
                        "LOCK_BUSY"
                    ) from exc

                raise

            self.verify()

            emit("LOCK ACQUIRED")
            emit(f"PID: {os.getpid()}")
            emit(f"FD: {self.fd}")

            return self

        except BaseException:
            self.close()
            raise

    def verify(self):
        require(
            self.dirfd is not None
            and self.fd is not None,
            "LOCK_NOT_OPEN",
        )

        directory = os.fstat(self.dirfd)
        current = self.config.root.lstat()

        validate_root(directory)
        validate_root(current)

        require(
            (directory.st_dev, directory.st_ino)
            == (current.st_dev, current.st_ino)
            == (self.config.directory_identity.device, self.config.directory_identity.inode),
            "FIXTURE_DIRECTORY_CHANGED",
        )

        validate_lock(os.fstat(self.fd), self.config.identity)

        validate_lock(
            os.stat(
                LOCK_NAME,
                dir_fd=self.dirfd,
                follow_symlinks=False,
            ), self.config.identity
        )

        validate_lock(self.config.lock_path.lstat(), self.config.identity)

        require(
            not os.get_inheritable(self.fd),
            "PARENT_FD_INHERITABLE",
        )

        fdinfo = Path(
            f"/proc/self/fdinfo/{self.fd}"
        ).read_text()

        require(
            any(
                line.startswith("lock:")
                and "FLOCK" in line.split()
                and "WRITE" in line.split()
                and self.config.identity.kernel_id in line.split()
                for line in fdinfo.splitlines()
            ),
            "PARENT_FLOCK_NOT_FOUND",
        )

    def close(self):
        try:
            if self.fd is not None:
                fd = self.fd
                self.fd = None
                os.close(fd)

        finally:
            if self.dirfd is not None:
                fd = self.dirfd
                self.dirfd = None
                os.close(fd)

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        emit("PARENT FD CLOSED")


class NativeCommandAdapter:

    def __init__(self, command_class, lock):
        self.command_class = command_class
        self.lock = lock

        self.original_run = command_class.run
        self.original_factory = asyncio.create_subprocess_exec

        self.expected = None
        self.frozen_args = None
        self.frozen_env = None
        self.frozen_process_env = None

        self.registrations = 0
        self.calls = 0
        self.injections = 0
        self.spawned_pid = None

    def register(self, command):
        self.lock.verify()

        require(
            type(command) is self.command_class,
            "UNEXPECTED_COMMAND_TYPE",
        )

        require(
            self.registrations == 0
            and self.expected is None,
            "REPEATED_COMMAND_REGISTRATION",
        )

        allowed_args = self.lock.config.child_args(self.lock.fd)

        allowed_env = {
            "HOME": str(self.lock.config.root),
            "PATH": "/usr/bin:/bin",
        }

        require(
            tuple(command.args) == allowed_args,
            "UNAUTHORIZED_FIXTURE_ARGUMENTS",
        )

        require(
            dict(command.env) == allowed_env,
            "UNAUTHORIZED_FIXTURE_ENVIRONMENT",
        )

        require(
            command.wait_for is None
            and command.cpu_affinity is None,
            "UNEXPECTED_FIXTURE_COMMAND_OPTIONS",
        )

        self.expected = command
        self.frozen_args = tuple(command.args)
        self.frozen_env = tuple(
            sorted(command.env.items())
        )

        self.frozen_process_env = tuple(
            sorted(
                (dict(os.environ) | allowed_env).items()
            )
        )

        self.registrations += 1

        emit("DYNAMIC COMMAND REGISTERED")

    def verify_command(self, command):
        self.lock.verify()

        require(
            command is self.expected
            and self.expected is not None,
            "UNEXPECTED_COMMAND_INSTANCE",
        )

        require(
            tuple(command.args) == self.frozen_args,
            "COMMAND_ARGUMENTS_CHANGED",
        )

        require(
            tuple(sorted(command.env.items()))
            == self.frozen_env,
            "COMMAND_ENVIRONMENT_CHANGED",
        )

        require(
            command.wait_for is None
            and command.cpu_affinity is None,
            "COMMAND_OPTIONS_CHANGED",
        )

    def build_adapted_run(self):
        original = self.original_run
        adapter = self

        require(
            inspect.iscoroutinefunction(original)
            and original.__closure__ is None,
            "UNEXPECTED_NATIVE_RUN",
        )

        require(
            original.__globals__.get("asyncio") is asyncio,
            "UNEXPECTED_ASYNCIO_BINDING",
        )

        async def scoped_factory(*args, **kwargs):
            adapter.verify_command(adapter.expected)

            require(
                tuple(args)
                == (
                    "nice",
                    "-n",
                    "-4",
                    *adapter.frozen_args,
                ),
                "UNEXPECTED_SUBPROCESS_ARGUMENTS",
            )

            require(
                adapter.injections == 0,
                "REPEATED_SUBPROCESS_INJECTION",
            )

            require(
                set(kwargs) == {
                    "env",
                    "stdout",
                    "stderr",
                },
                "UNEXPECTED_SUBPROCESS_OPTIONS",
            )

            require(
                tuple(sorted(kwargs["env"].items()))
                == adapter.frozen_process_env,
                "SUBPROCESS_ENVIRONMENT_CHANGED",
            )

            require(
                kwargs["stdout"] == asyncio.subprocess.PIPE
                and kwargs["stderr"] == asyncio.subprocess.PIPE,
                "UNEXPECTED_SUBPROCESS_STREAMS",
            )

            validate_child(adapter.lock.config)

            kwargs["pass_fds"] = (adapter.lock.fd,)
            kwargs["close_fds"] = True

            adapter.injections += 1

            emit(
                f"SCOPED INJECTION: "
                f"{kwargs['pass_fds']}"
            )

            process = await adapter.original_factory(
                *args,
                **kwargs,
            )

            adapter.spawned_pid = process.pid

            emit(f"Spawned PID: {process.pid}")

            return process

        class AsyncioFacade:

            def __getattr__(self, name):
                if name == "create_subprocess_exec":
                    return scoped_factory

                return getattr(asyncio, name)

        scoped_globals = dict(original.__globals__)
        scoped_globals["asyncio"] = AsyncioFacade()

        adapted = types.FunctionType(
            original.__code__,
            scoped_globals,
            original.__name__,
            original.__defaults__,
            original.__closure__,
        )

        adapted.__kwdefaults__ = original.__kwdefaults__

        require(
            adapted.__code__ is original.__code__,
            "NATIVE_BYTECODE_MISMATCH",
        )

        return adapted

    @contextmanager
    def installed(self):
        adapted = self.build_adapted_run()

        async def intercepted_run(command):
            self.verify_command(command)

            require(
                self.calls == 0,
                "REPEATED_COMMAND_RUN",
            )

            self.calls += 1

            return await adapted(command)

        require(
            self.command_class.run is self.original_run,
            "NATIVE_RUN_ALREADY_MODIFIED",
        )

        self.command_class.run = intercepted_run

        try:
            emit("COMMAND ADAPTER INSTALLED")
            yield self

        finally:
            self.command_class.run = self.original_run

            require(
                asyncio.create_subprocess_exec
                is self.original_factory,
                "GLOBAL_ASYNCIO_MODIFIED",
            )

            emit("COMMAND ADAPTER RESTORED")
            emit("GLOBAL ASYNCIO UNCHANGED")


async def run_fixture_lifecycle(lock):
    import uvloop

    from batocera_launch.command import Command
    from batocera_launch.emulator import Emulator
    from batocera_launch.launch import _run
    from batocera_launch_libretro import Libretro

    require(
        isinstance(
            asyncio.get_running_loop(),
            uvloop.Loop,
        ),
        "UNEXPECTED_EVENT_LOOP",
    )

    require(
        _run.__globals__.get("Emulator") is Emulator,
        "UNEXPECTED_NATIVE_ORCHESTRATOR",
    )

    require(
        "before_run" not in Libretro.__dict__
        and Libretro.before_run is Emulator.before_run,
        "UNEXPECTED_LIBRETRO_HOOK",
    )

    original_hook = Libretro.before_run
    original_run = Command.run

    original_create = inspect.getattr_static(
        Emulator,
        "create",
    )

    require(
        isinstance(original_create, staticmethod),
        "UNEXPECTED_CREATE_DESCRIPTOR",
    )

    hook_instance = object.__new__(Libretro)

    adapter = NativeCommandAdapter(Command, lock)

    args_token = object()
    profiler_token = object()

    events = []

    def record(event):
        lock.verify()
        events.append(event)
        emit(event)

    async def coordinated_hook(self, command, /):
        require(
            self is hook_instance,
            "UNEXPECTED_HOOK_INSTANCE",
        )

        lock.verify()

        await original_hook(self, command)

        adapter.register(command)

    class FixtureEmulator:

        async def __aenter__(self):
            record("FIXTURE ENTER")
            return self

        async def run(self):
            record("FIXTURE RUN")

            command = Command(
                args=list(lock.config.child_args(lock.fd)),
                env={
                    "HOME": str(lock.config.root),
                    "PATH": "/usr/bin:/bin",
                },
            )

            await hook_instance.before_run(command)

            result = await command.run()

            record("FIXTURE CHILD EXIT")

            emit(f"Native Command exit: {result}")

            return result

        async def __aexit__(
            self,
            exc_type,
            exc,
            traceback,
        ):
            record("FIXTURE EXIT")

            emit(
                "Fixture exception: "
                f"{exc_type.__name__ if exc_type else 'None'}"
            )

            return False

    def fixture_create(args, profiler, /):
        require(
            args is args_token
            and profiler is profiler_token,
            "UNEXPECTED_CREATE_ARGUMENTS",
        )

        require(
            not events,
            "REPEATED_FIXTURE_CREATE",
        )

        record("FIXTURE CREATE")

        return FixtureEmulator()

    with adapter.installed():
        try:
            Libretro.before_run = coordinated_hook

            Emulator.create = staticmethod(
                fixture_create
            )

            emit("FIXTURE FACTORY INSTALLED")
            emit("LIBRETRO HOOK INSTALLED")

            lock.verify()

            result = await _run(
                args_token,
                profiler_token,
            )

            lock.verify()

            require(
                events == [
                    "FIXTURE CREATE",
                    "FIXTURE ENTER",
                    "FIXTURE RUN",
                    "FIXTURE CHILD EXIT",
                    "FIXTURE EXIT",
                ],
                "UNEXPECTED_LIFECYCLE_ORDER",
            )

            require(
                adapter.registrations == 1
                and adapter.calls == 1
                and adapter.injections == 1
                and adapter.spawned_pid is not None,
                "ADAPTER_COUNTER_MISMATCH",
            )

            emit("NATIVE ORCHESTRATOR: PASS")

        finally:
            Emulator.create = original_create

            if "before_run" in Libretro.__dict__:
                del Libretro.before_run

            emit("FIXTURE FACTORY RESTORED")
            emit("LIBRETRO HOOK RESTORED")

    require(
        inspect.getattr_static(Emulator, "create")
        is original_create,
        "CREATE_RESTORE_FAILED",
    )

    require(
        "before_run" not in Libretro.__dict__
        and Libretro.before_run is original_hook,
        "HOOK_RESTORE_FAILED",
    )

    require(
        Command.run is original_run,
        "COMMAND_RESTORE_FAILED",
    )

    lock.verify()

    emit("Native methods restored: PASS")
    emit("Parent lock after lifecycle: PASS")

    return result


def normalize_exit_code(result):
    require(
        type(result) is int,
        "INVALID_NATIVE_EXIT_CODE",
    )

    if -64 <= result < 0:
        return 128 + abs(result)

    require(
        0 <= result <= 255,
        "UNSUPPORTED_NATIVE_EXIT_CODE",
    )

    return result


def main():
    try:
        parser = StrictParser(allow_abbrev=False)
        parser.add_argument("--root", required=True)
        modes = parser.add_mutually_exclusive_group(required=True)
        for name in ("check", "probe", "fixture"):
            modes.add_argument("--" + name, dest="mode", action="store_const", const="--" + name)
        args = parser.parse_args()
        mode = args.mode
        config = validate_runtime(args.root)
        validate_compatibility(config)

        if mode == "--check":
            emit("COMPATIBILITY CHECK: PASS")
            return EXIT_OK

        with ExecutionLock(config) as lock:
            if mode == "--probe":
                lock.verify()
                emit("LOCK PROBE: PASS")
                return EXIT_OK

            import uvloop

            logging.basicConfig(
                level=logging.DEBUG,
                format="%(levelname)s %(message)s",
            )

            result = uvloop.run(
                run_fixture_lifecycle(lock)
            )

            lock.verify()

            result = normalize_exit_code(result)

            emit(f"Lifecycle result: {result}")

        if result == EXIT_OK:
            emit("INTEGRATED FIXTURE: PASS")

        return result

    except DeferredError as exc:
        emit(f"DEFERRED: {exc}")
        return EXIT_DEFERRED

    except KeyboardInterrupt:
        emit("INTERRUPTED")
        return EXIT_INTERRUPTED

    except Exception as exc:
        emit(
            f"BLOCKED: {type(exc).__name__}: {exc}"
        )
        return EXIT_BLOCKED


if __name__ == "__main__":
    sys.exit(main())

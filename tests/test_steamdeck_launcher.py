import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from steamdeck_launcher import build_runtime_command, main


def steam_argv(steam):
    return [
        f"{steam}/steamrt64/steam-launch-wrapper",
        "--oom-score-adjust", "900", "--",
        f"{steam}/steamrt64/reaper",
        "SteamLaunch", "AppId=1118310", "--",
        f"{steam}/steamapps/common/SteamLinuxRuntime_sniper/_v2-entry-point",
        "--verb=waitforexitandrun", "--",
        f"{steam}/steamapps/common/RetroArch/retroarch.sh",
    ]


class RuntimeCommandTests(unittest.TestCase):
    def setUp(self):
        self.argv = steam_argv("/example/Steam Library")
        self.kwargs = dict(
            retroarch_dir="/example/Steam Library/steamapps/common/RetroArch",
            runtime_script="/example/private fixture/steamdeck_runtime.sh",
            lock_device=66312, lock_inode=3213084)

    def test_standard_command(self):
        original = self.argv[:]
        self.assertEqual(build_runtime_command(self.argv, **self.kwargs),
                         original[:-1] + [self.kwargs["runtime_script"],
                         "--lock-device", "66312", "--lock-inode", "3213084"])
        self.assertEqual(self.argv, original)

    def test_fixture_command(self):
        standard = build_runtime_command(self.argv, **self.kwargs)
        self.assertEqual(build_runtime_command(self.argv, fixture_config=True,
                                               **self.kwargs),
                         standard + ["--fixture-config"])

    def test_invalid_profiles(self):
        for value in (None, 0, 1, "true", "--fixture-config"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                build_runtime_command(self.argv, fixture_config=value, **self.kwargs)

    def test_invalid_identity(self):
        for key, values in (("lock_device", (-1, True, "1", 1.0, None)),
                            ("lock_inode", (0, -1, True, "1", 1.0, None))):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    build_runtime_command(self.argv, **(self.kwargs | {key: value}))

    def test_zero_device(self):
        command = build_runtime_command(self.argv, **(self.kwargs | {"lock_device": 0}))
        self.assertEqual(command[-3], "0")

    def test_invalid_paths(self):
        for key, values in (
            ("retroarch_dir", ("steamapps/common/RetroArch", "/wrong/RetroArch",
                              "/a/../steamapps/common/RetroArch")),
            ("runtime_script", ("steamdeck_runtime.sh", "/a/other.sh",
                                "/a/../steamdeck_runtime.sh")),
        ):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    build_runtime_command(self.argv, **(self.kwargs | {key: value}))

    def test_invalid_steam_structure(self):
        variants = [[], self.argv[:-1], self.argv + ["--extra"]]
        for index in range(len(self.argv)):
            changed = self.argv[:]
            changed[index] = "unexpected"
            variants.append(changed)
        for argv in variants:
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                build_runtime_command(argv, **self.kwargs)

    def test_non_linux_refused(self):
        with patch("steamdeck_launcher.sys.platform", "win32"), \
                patch("steamdeck_launcher.os.execv") as execute, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["/unused", "--", *self.argv]), 125)
            execute.assert_not_called()


@unittest.skipUnless(sys.platform == "linux", "Linux file metadata required")
class LauncherTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "private fixture"
        self.root.mkdir(mode=0o700)
        self.root.chmod(0o700)
        self.script = self.root / "steamdeck_runtime.sh"
        self.lock = self.root / "retrosync.lock"
        self.base = self.root / "retroarch.base.cfg"
        self.test = self.root / "retroarch.test.cfg"
        for path in (self.script, self.lock, self.base, self.test):
            path.write_text("fixture", encoding="utf-8")
            path.chmod(0o700 if path == self.script else 0o600)
        steam = str(Path(temp.name).resolve() / "Steam Library")
        self.cwd = steam + "/steamapps/common/RetroArch"
        self.argv = steam_argv(steam)

    def invoke(self, args, *, error=None):
        with patch("steamdeck_launcher.os.getcwd", return_value=self.cwd), \
                patch("steamdeck_launcher.os.execv", side_effect=error) as execute, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            result = main(args)
        return result, execute, stderr.getvalue()

    def arguments(self, fixture=False):
        return [str(self.root)] + (["--fixture-config"] if fixture else []) + [
            "--", *self.argv]

    def assert_blocked(self, args=None):
        result, execute, stderr = self.invoke(self.arguments() if args is None else args)
        self.assertEqual(result, 125)
        execute.assert_not_called()
        self.assertIn("RetroSync launcher blocked:", stderr)

    def check_launch(self, fixture):
        info = self.lock.stat()
        expected = self.argv[:-1] + [str(self.script), "--lock-device",
                    str(info.st_dev), "--lock-inode", str(info.st_ino)]
        if fixture:
            expected.append("--fixture-config")
        result, execute, stderr = self.invoke(self.arguments(fixture))
        execute.assert_called_once_with(expected[0], expected)
        self.assertEqual(stderr, "")
        # A mocked execv returns; real execv replaces the process.
        self.assertEqual(result, 125)

    def test_standard_launch(self):
        self.check_launch(False)

    def test_fixture_launch(self):
        self.check_launch(True)

    def test_standard_does_not_require_configs(self):
        self.base.unlink()
        self.test.unlink()
        self.check_launch(False)

    def test_exec_failure(self):
        result, execute, stderr = self.invoke(self.arguments(), error=OSError("exec failed"))
        self.assertEqual(result, 125)
        execute.assert_called_once()
        self.assertIn("exec failed", stderr)

    def test_invalid_arguments(self):
        for args in ([], [str(self.root)], [str(self.root), "--"],
                     [str(self.root), "--unknown", "--", *self.argv],
                     [str(self.root), "--fixture-config", "--fixture-config", "--", *self.argv],
                     self.arguments() + ["--extra"]):
            with self.subTest(args=args):
                self.assert_blocked(args)

    def test_relative_root(self):
        self.assert_blocked(["relative", "--", *self.argv])

    def test_noncanonical_root(self):
        self.assert_blocked([str(self.root) + "/../" + self.root.name, "--", *self.argv])

    def test_symlink_root(self):
        alias = self.root.parent / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.assert_blocked([str(alias), "--", *self.argv])

    def test_public_root(self):
        self.root.chmod(0o755)
        self.assert_blocked()

    def test_missing_script(self):
        self.script.unlink()
        self.assert_blocked()

    def test_nonexecutable_script(self):
        self.script.chmod(0o600)
        self.assert_blocked()

    def test_missing_lock(self):
        self.lock.unlink()
        self.assert_blocked()
        self.assertFalse(self.lock.exists())

    def test_invalid_lock_mode(self):
        for mode in (0o400, 0o644, 0o700):
            with self.subTest(mode=mode):
                self.lock.chmod(mode)
                self.assert_blocked()

    def test_symlink_files(self):
        for path in (self.script, self.lock, self.base, self.test):
            with self.subTest(path=path):
                target = path.with_suffix(".target")
                path.rename(target)
                try:
                    path.symlink_to(target)
                    self.assert_blocked(self.arguments(True))
                finally:
                    path.unlink()
                    target.rename(path)

    def test_hardlink_files(self):
        for path in (self.script, self.lock, self.base, self.test):
            with self.subTest(path=path):
                alias = path.with_suffix(".alias")
                os.link(path, alias)
                try:
                    self.assert_blocked(self.arguments(True))
                finally:
                    alias.unlink()

    def test_missing_configs(self):
        for path in (self.base, self.test):
            with self.subTest(path=path):
                path.unlink()
                try:
                    self.assert_blocked(self.arguments(True))
                finally:
                    path.write_text("fixture", encoding="utf-8")
                    path.chmod(0o600)

    def test_invalid_config_modes(self):
        for path in (self.base, self.test):
            for mode in (0o400, 0o644, 0o700):
                with self.subTest(path=path, mode=mode):
                    path.chmod(mode)
                    try:
                        self.assert_blocked(self.arguments(True))
                    finally:
                        path.chmod(0o600)

    def test_fifo_lock(self):
        self.lock.unlink()
        os.mkfifo(self.lock, 0o600)
        self.assert_blocked()

    def test_wrong_owner(self):
        with patch("steamdeck_launcher.os.getuid", return_value=os.getuid() + 1):
            self.assert_blocked()

    def test_exact_root_mode(self):
        for mode in (0o500, 0o600, 0o710, 0o1700):
            with self.subTest(mode=oct(mode)):
                self.root.chmod(mode)
                try:
                    self.assert_blocked()
                finally:
                    self.root.chmod(0o700)
        self.check_launch(False)

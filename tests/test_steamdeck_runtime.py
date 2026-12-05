import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from execution_lock import local_execution_lock

SCRIPT = Path(__file__).resolve().parents[1] / "steamdeck_runtime.sh"

FAKE = """import json, os, sys
info = os.fstat(3)
print(json.dumps({"args": sys.argv[1:], "device": info.st_dev,
                  "inode": info.st_ino, "library": os.environ["LD_LIBRARY_PATH"]}),
      flush=True)
if os.environ.get("TEST_HOLD") == "1":
    sys.stdin.read()
sys.exit(int(os.environ.get("TEST_EXIT", "0")))
"""


@unittest.skipUnless(sys.platform == "linux", "Linux flock required")
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        import select
        self.select = select
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "private fixture"
        self.root.mkdir(mode=0o700)
        self.root.chmod(0o700)
        self.script = self.root / SCRIPT.name
        shutil.copyfile(SCRIPT, self.script)
        self.script.chmod(0o700)
        self.lock = self.root / "retrosync.lock"
        self.base = self.root / "retroarch.base.cfg"
        self.config = self.root / "retroarch.test.cfg"
        for path in (self.lock, self.base, self.config):
            path.write_bytes(b"fixture")
            path.chmod(0o600)
        self.identity = self.lock.stat()
        self.cwd = self.root.parent / "Steam Library/steamapps/common/RetroArch"
        self.cwd.mkdir(parents=True)
        self.fake = self.cwd / "retroarch"
        self.fake.write_text("#!" + sys.executable + "\n" + FAKE, encoding="utf-8")
        self.fake.chmod(0o700)
        self.args = ["--lock-device", str(self.identity.st_dev),
                     "--lock-inode", str(self.identity.st_ino)]
        self.env = dict(os.environ, LD_LIBRARY_PATH="", TEST_HOLD="0", TEST_EXIT="0")

    def command(self, args=None):
        return ["/bin/sh", str(self.script), *(self.args if args is None else args)]

    def run_runtime(self, args=None, *, cwd=None, env=None):
        return subprocess.run(self.command(args), cwd=cwd or self.cwd,
                              env=self.env if env is None else env,
                              capture_output=True, text=True, timeout=10)

    def assert_identity(self):
        info = self.lock.stat()
        self.assertEqual((info.st_dev, info.st_ino),
                         (self.identity.st_dev, self.identity.st_ino))
        self.assertEqual(self.lock.read_bytes(), b"fixture")

    def assert_available(self):
        self.assert_identity()
        with local_execution_lock(self.root) as report:
            self.assertEqual(report["status"], "ACQUIRED")
            self.assertIs(report["write_authorized"], False)
            self.assertIs(report["coordination_verified"], False)

    def assert_blocked(self, args=None, *, cwd=None):
        result = self.run_runtime(args, cwd=cwd)
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("RetroSync runtime blocked:", result.stderr)

    def check_launch(self, fixture):
        args = self.args + (["--fixture-config"] if fixture else [])
        result = self.run_runtime(args)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        expected = ["--config", str(self.base), "--appendconfig", str(self.config)] if fixture else []
        self.assertEqual(report["args"], expected)
        self.assertEqual(report["device"], self.identity.st_dev)
        self.assertEqual(report["inode"], self.identity.st_ino)
        self.assertEqual(report["library"], ":" + str(self.cwd))
        self.assert_available()

    def test_standard(self):
        self.check_launch(False)

    def test_fixture(self):
        self.check_launch(True)

    def test_standard_without_configs(self):
        self.base.unlink()
        self.config.unlink()
        self.check_launch(False)

    def test_emulator_exit_codes(self):
        for code in (1, 2, 42, 75, 125):
            with self.subTest(code=code):
                result = self.run_runtime(env=dict(self.env, TEST_EXIT=str(code)))
                self.assertEqual(result.returncode, code)
                self.assertEqual(json.loads(result.stdout)["args"], [])
                self.assert_available()

    def test_python_excludes_runtime(self):
        with local_execution_lock(self.root) as report:
            self.assertEqual(report["status"], "ACQUIRED")
            result = self.run_runtime()
            self.assertEqual(result.returncode, 75, result.stderr)
            self.assertEqual(result.stdout, "")
        self.assert_available()

    def start_holder(self):
        child = subprocess.Popen(self.command(), cwd=self.cwd,
                                 env=dict(self.env, TEST_HOLD="1"),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True,
                                 start_new_session=True)
        self.addCleanup(self.cleanup_holder, child)
        ready, _, _ = self.select.select([child.stdout], [], [], 10)
        self.assertTrue(ready, "Runtime did not report readiness")
        report = json.loads(child.stdout.readline())
        self.assertEqual(report["inode"], self.identity.st_ino)
        return child

    def cleanup_holder(self, child):
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
        child.communicate(timeout=10)

    def check_contention(self):
        with local_execution_lock(self.root) as report:
            self.assertEqual(report["status"], "DEFERRED")
            self.assertEqual(report["reason"], "LOCK_BUSY")
            self.assertIs(report["write_authorized"], False)
            self.assertIs(report["coordination_verified"], False)
        result = self.run_runtime()
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_runtime_excludes_python_and_runtime(self):
        child = self.start_holder()
        self.check_contention()
        child.communicate(timeout=10)
        self.assertEqual(child.returncode, 0)
        self.assert_available()

    def test_forced_exit_releases(self):
        child = self.start_holder()
        self.check_contention()
        os.killpg(child.pid, signal.SIGKILL)
        child.communicate(timeout=10)
        self.assertEqual(child.returncode, -signal.SIGKILL)
        self.assert_available()

    def test_invalid_arguments(self):
        for args in ([], self.args[:-1], self.args + ["--unknown"],
                     self.args + ["--fixture-config", "--fixture-config"],
                     ["--lock-inode", self.args[3], "--lock-device", self.args[1]]):
            with self.subTest(args=args):
                self.assert_blocked(args)
        self.assert_available()

    def test_invalid_identity(self):
        for index, values in ((1, ("abc", "-1", "01", str(self.identity.st_dev + 1))),
                              (3, ("abc", "-1", "0", "01", str(self.identity.st_ino + 1)))):
            for value in values:
                with self.subTest(index=index, value=value):
                    args = self.args[:]
                    args[index] = value
                    self.assert_blocked(args)
        self.assert_available()

    def test_wrong_cwd(self):
        self.assert_blocked(cwd=self.root)
        self.assert_available()

    def test_public_root(self):
        self.root.chmod(0o755)
        self.assert_blocked()
        self.root.chmod(0o700)
        self.assert_available()

    def test_missing_emulator(self):
        self.fake.unlink()
        self.assert_blocked()
        self.assert_available()

    def test_nonexecutable_emulator(self):
        self.fake.chmod(0o600)
        self.assert_blocked()
        self.assert_available()

    def test_missing_lock(self):
        self.lock.unlink()
        self.assert_blocked()
        self.assertFalse(self.lock.exists())

    def test_fifo_lock(self):
        self.lock.unlink()
        os.mkfifo(self.lock, 0o600)
        self.assert_blocked()

    def test_invalid_lock_modes(self):
        for mode in (0o400, 0o644, 0o700):
            with self.subTest(mode=mode):
                self.lock.chmod(mode)
                self.assert_blocked()
        self.lock.chmod(0o600)
        self.assert_available()

    def test_symlink_files(self):
        for path in (self.lock, self.base, self.config):
            with self.subTest(path=path):
                target = path.with_suffix(".target")
                path.rename(target)
                try:
                    path.symlink_to(target)
                    self.assert_blocked(self.args + ["--fixture-config"])
                finally:
                    path.unlink()
                    target.rename(path)
                self.assert_available()

    def test_hardlink_files(self):
        for path in (self.lock, self.base, self.config):
            with self.subTest(path=path):
                alias = path.with_suffix(".alias")
                os.link(path, alias)
                try:
                    self.assert_blocked(self.args + ["--fixture-config"])
                finally:
                    alias.unlink()
                self.assert_available()

    def test_missing_configs(self):
        for path in (self.base, self.config):
            with self.subTest(path=path):
                path.unlink()
                self.assert_blocked(self.args + ["--fixture-config"])
                self.assert_available()
                path.write_bytes(b"fixture")
                path.chmod(0o600)

    def test_invalid_config_modes(self):
        for path in (self.base, self.config):
            for mode in (0o400, 0o644, 0o700):
                with self.subTest(path=path, mode=mode):
                    path.chmod(mode)
                    self.assert_blocked(self.args + ["--fixture-config"])
                    self.assert_available()
                    path.chmod(0o600)

    def test_lock_disappears_before_open(self):
        # Inject a deterministic failure after the final pre-open stat.
        # Only the temporary fixture lock is removed.
        stat_path = shutil.which("stat")
        self.assertIsNotNone(stat_path)
        shim_dir = self.root / "bin"
        shim_dir.mkdir()
        shim = shim_dir / "stat"
        shim.write_text(
            "#!" + sys.executable + "\n"
            "import os, subprocess, sys\n"
            "args = sys.argv[1:]\n"
            "result = subprocess.run([os.environ['TEST_REAL_STAT'], *args], "
            "capture_output=True)\n"
            "if result.returncode == 0 and args == "
            "['-c', '%d:%i', '--', os.environ['TEST_LOCK']]:\n"
            "    os.unlink(os.environ['TEST_LOCK'])\n"
            "sys.stdout.buffer.write(result.stdout)\n"
            "sys.stderr.buffer.write(result.stderr)\n"
            "sys.exit(result.returncode)\n",
            encoding="utf-8")
        shim.chmod(0o700)
        env = dict(self.env, PATH=str(shim_dir) + os.pathsep + os.environ["PATH"],
                   TEST_REAL_STAT=stat_path, TEST_LOCK=str(self.lock))
        result = self.run_runtime(env=env)
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("RetroSync runtime blocked: Cannot open lock", result.stderr)
        self.assertFalse(self.lock.exists())

    def test_descendant_retains_lock_after_parent_death(self):
        # The runtime execs this fake emulator. Its forked child inherits
        # FD 3 and the output pipe, which provides a bounded readiness signal.
        self.fake.write_text(
            "#!" + sys.executable + "\n"
            "import json, os, sys\n"
            "pid = os.fork()\n"
            "if pid == 0:\n"
            "    info = os.fstat(3)\n"
            "    print(json.dumps({'pid': os.getpid(), 'parent': os.getppid(), "
            "'device': info.st_dev, 'inode': info.st_ino}), flush=True)\n"
            "    sys.stdin.read()\n"
            "    os.close(3)\n"
            "    print('RELEASED', flush=True)\n"
            "    os._exit(0)\n"
            "os.waitpid(pid, 0)\n",
            encoding="utf-8")
        parent = subprocess.Popen(
            self.command(), cwd=self.cwd, env=self.env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=True)

        def cleanup():
            # The group may still contain the descendant after parent.wait().
            try:
                os.killpg(parent.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            parent.communicate(timeout=10)

        self.addCleanup(cleanup)
        ready, _, _ = self.select.select([parent.stdout], [], [], 10)
        self.assertTrue(ready, "Descendant did not report readiness")
        report = json.loads(parent.stdout.readline())
        self.assertEqual(report["parent"], parent.pid)
        self.assertEqual(report["device"], self.identity.st_dev)
        self.assertEqual(report["inode"], self.identity.st_ino)
        self.assertNotEqual(report["pid"], parent.pid)
        self.check_contention()
        parent.kill()
        self.assertEqual(parent.wait(timeout=10), -signal.SIGKILL)
        # Parent is reaped, but the descendant still holds the same FD.
        self.check_contention()
        stdout, stderr = parent.communicate(timeout=10)
        self.assertEqual(stdout.strip(), "RELEASED", stderr)
        self.assert_available()

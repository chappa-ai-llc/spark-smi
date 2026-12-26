"""--setup-agent / --remove-agent (#30): what root is asked to do, where the
token goes, and what is refused. No test runs sudo or touches /etc."""
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spark_smi import VERSION, agentsetup as a, app, cluster  # noqa: E402

TOKEN = "s3cret-token-value"


class Pieces(unittest.TestCase):
    def test_unit_is_the_packaged_one_run_from_the_copy(self):
        text = a.unit_text()
        self.assertTrue(text.startswith(a.MARKER))
        self.assertIn(f"\nExecStart={a.LIBDIR}/spark-smi --serve\n", text)
        self.assertNotIn("/usr/bin/spark-smi", text)
        for line in ("LoadCredential=token:/etc/spark-smi/token", "DynamicUser=yes", "ProtectHome=yes"):
            self.assertIn(f"\n{line}\n", text)

    def test_code_tar_runs_on_its_own_and_belongs_to_root(self):
        with tempfile.TemporaryDirectory() as d:
            with tarfile.open(fileobj=io.BytesIO(a.code_tar())) as t:
                members = t.getmembers()
                for m in members:
                    self.assertEqual((m.uid, m.gid), (0, 0), m.name)
                    self.assertFalse(m.mode & 0o022, m.name)
                    self.assertTrue(m.isfile() or m.isdir(), m.name)
                    self.assertEqual(m.name.split("/")[0], "spark-smi.new", m.name)
                    if m.isfile():
                        path = os.path.join(d, m.name)
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        with open(path, "wb") as f:
                            f.write(t.extractfile(m).read())
            names = {m.name for m in members}
            self.assertIn("spark-smi.new/spark_smi/spark-smi.service", names)
            self.assertIn("spark-smi.new/psutil/__init__.py", names)
            code = os.path.join(d, "spark-smi.new", "spark-smi")
            # -S: no site-packages, so only the copy's own modules can load
            out = subprocess.run([sys.executable, "-I", "-S", code, "--version"], cwd=d,
                                 capture_output=True, text=True)
        self.assertEqual(out.stdout, f"spark-smi {VERSION}\n", out.stderr)

    def test_token_must_be_one_printable_word(self):
        self.assertEqual(a.clean_token(TOKEN + "\n", "x"), TOKEN)
        for bad in ("", "\n", "two words", "a\nb", "a\x00b", "é"):
            with self.assertRaises(a.SetupError):
                a.clean_token(bad, "x")

    def test_token_from_refuses_an_option_as_a_host(self):
        with mock.patch.object(a.subprocess, "run") as run:
            for bad in ("", "-oProxyCommand=x", "a b", "a;b", "$(x)"):
                with self.assertRaises(a.SetupError):
                    a.fetch_token(bad)
            run.assert_not_called()

    def test_unit_kinds(self):
        with tempfile.TemporaryDirectory() as d:
            etc, pkg = os.path.join(d, "etc"), os.path.join(d, "pkg")
            with mock.patch.multiple(a, UNIT_ETC=etc, UNIT_PACKAGED=(pkg,)):
                self.assertEqual(a.unit_kind(), "copy")
                open(pkg, "w").close()
                self.assertEqual(a.unit_kind(), "package")
                with open(etc, "w") as f:
                    f.write("[Unit]\n")
                self.assertEqual(a.unit_kind(), "hand")
                with open(etc, "w") as f:
                    f.write(a.unit_text())
                self.assertEqual(a.unit_kind(), "package")
                os.unlink(etc)
                os.symlink("/dev/null", etc)     # systemctl mask
                self.assertEqual(a.unit_kind(), "hand")


class FlowCase(unittest.TestCase):
    """setup() with root_run recorded instead of run. `ssh` is what the
    other node prints, or a function run in ssh's place."""

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        env = {"HOME": self.home.name, "PATH": os.environ["PATH"]}
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.calls, self.agent_token = [], None
        self.mine = os.path.join(self.home.name, ".config", "spark-smi", "token")
        self.dropins, self.waited_tls = os.path.join(self.home.name, "dropins"), None

    def wait(self, answer):
        def wait_answer(seconds=20, tls=False):
            self.waited_tls = tls
            return answer
        return wait_answer

    def root(self, argv, data=None, capture=False, check=True):
        self.calls.append((argv, data))
        rc, out = 0, b""
        if argv[0] == "test":
            rc = 0 if self.agent_token else 1
        elif argv[0] == "cat":
            out = (self.agent_token + "\n").encode()
        return subprocess.CompletedProcess(argv, rc, out)

    def go(self, argv, kind="copy", answer=True, port=False, runs=True, ssh=None):
        real = subprocess.run

        def run(cmd, **kw):
            if cmd[0] == "ssh" and callable(ssh):
                return ssh(real, cmd, kw)
            if cmd[0] == "ssh":
                return subprocess.CompletedProcess(cmd, 0 if ssh else 255, (ssh or "").encode())
            if cmd[0].endswith(".new/spark-smi"):
                return subprocess.CompletedProcess(cmd, 0 if runs else 1, f"spark-smi {VERSION}\n".encode())
            return real(cmd, **kw)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.multiple(a, _preflight=lambda: None, root_run=self.root, unit_kind=lambda: kind,
                                 _active=lambda: False, _port_open=lambda: port, _dropins=lambda: [], DROPIN_DIR=self.dropins,
                                 PYTHON=sys.executable, wait_answer=self.wait(answer)), \
                mock.patch.object(a.subprocess, "run", run), \
                mock.patch.object(sys, "stdin", io.StringIO("")), \
                mock.patch.object(sys, "argv", ["spark-smi"] + argv), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                app.main()
                code = 0
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def step(self, script):
        return [d for argv, d in self.calls if argv[-1] == script]

    def systemctl(self):
        return [argv[1] for argv, _ in self.calls if argv[0] == "systemctl"]

    def save_mine(self, text):
        os.makedirs(os.path.dirname(self.mine), exist_ok=True)
        with open(self.mine, "w") as f:
            f.write(text + "\n")

    def read_mine(self):
        with open(self.mine) as f:
            return f.read()


class Flow(FlowCase):
    def test_fresh_node_gets_token_code_unit_and_start(self):
        code, out, err = self.go(["--setup-agent", "--yes"])
        self.assertEqual((code, err), (0, ""))
        token = self.step(a.WRITE_TOKEN)[0].decode().strip()
        self.assertGreaterEqual(len(token), 40)
        self.assertEqual(self.step(a.WRITE_UNIT), [a.unit_text().encode()])
        self.assertEqual(len(self.step(a.SWAP)), 1)
        self.assertEqual(self.systemctl(), ["daemon-reload", "enable", "restart"])
        self.assertEqual(self.read_mine(), token + "\n")
        self.assertEqual(os.stat(self.mine).st_mode & 0o777, 0o600)
        # never shown, never an argument another user can read from ps
        self.assertNotIn(token, out + err)
        self.assertFalse([argv for argv, _ in self.calls if token in " ".join(argv)])

    def test_token_from_another_node_replaces_both(self):
        self.agent_token = "old-one"
        self.save_mine("old-one")
        code, out, _ = self.go(["--setup-agent", "--yes", "--token-from", "node-1"], ssh=TOKEN + "\n")
        self.assertEqual(code, 0)
        self.assertEqual(self.step(a.WRITE_TOKEN), [(TOKEN + "\n").encode()])
        self.assertEqual(self.read_mine(), TOKEN + "\n")
        self.assertNotIn(TOKEN, out)

    def test_agents_own_token_is_kept_and_saved_for_the_viewer(self):
        self.agent_token = TOKEN
        self.assertEqual(self.go(["--setup-agent", "-y"])[0], 0)
        self.assertEqual(self.step(a.WRITE_TOKEN), [])
        self.assertEqual(self.read_mine(), TOKEN + "\n")

    def test_viewers_token_is_used_and_a_different_one_is_not_lost(self):
        self.save_mine(TOKEN)
        self.assertEqual(self.go(["--setup-agent", "-y"])[0], 0)
        self.assertEqual(self.step(a.WRITE_TOKEN), [(TOKEN + "\n").encode()])
        self.agent_token = "another"
        code, out, _ = self.go(["--setup-agent", "-y"])
        self.assertEqual(code, 0)
        self.assertIn("holds a different token", out)
        self.assertEqual(self.read_mine(), TOKEN + "\n")

    def test_package_unit_is_used_as_it_is(self):
        self.assertEqual(self.go(["--setup-agent", "-y"], kind="package")[0], 0)
        self.assertEqual(self.step(a.UNPACK) + self.step(a.WRITE_UNIT), [])
        self.assertEqual(self.systemctl(), ["daemon-reload", "enable", "restart"])

    def test_refusals_change_nothing(self):
        for argv, kw, said in ((["--yes"], {"kind": "hand"}, "written by hand"),
                               (["--yes"], {"port": True}, "already listens"),
                               ([], {}, "add --yes"),
                               (["--yes", "--token-from", "node-1"], {}, "could not read")):
            code, _, err = self.go(["--setup-agent"] + argv, **kw)
            self.assertEqual(code, 1)
            self.assertIn(said, err)
            self.assertEqual(self.calls, [], said)
        self.assertFalse(os.path.exists(self.mine))

    def test_a_copy_that_does_not_run_never_replaces_the_old_one(self):
        code, _, err = self.go(["--setup-agent", "-y"], runs=False)
        self.assertEqual(code, 1)
        self.assertIn("does not run", err)
        self.assertEqual(self.step(a.SWAP) + self.step(a.WRITE_TOKEN) + self.systemctl(), [])

    def test_an_agent_that_does_not_answer_is_a_failure(self):
        code, _, err = self.go(["--setup-agent", "-y"], answer=False)
        self.assertEqual(code, 1)
        self.assertIn("did not start", err)
        self.assertEqual(self.calls[-1][0][0], "journalctl")

    def test_remove(self):
        with tempfile.NamedTemporaryFile() as unit, mock.patch.object(a, "UNIT_ETC", unit.name):
            self.assertEqual(self.go(["--remove-agent", "-y"])[0], 0)
            self.assertIn((["rm", "-rf", unit.name, a.LIBDIR], None), self.calls)
        self.assertEqual(self.systemctl(), ["disable", "daemon-reload"])

    def hand(self, name, text):
        os.makedirs(self.dropins, exist_ok=True)
        with open(os.path.join(self.dropins, name), "w") as f:
            f.write(text)

    def test_share_tasks_is_written_kept_changed_and_stopped(self):
        go = lambda *more, **kw: self.go(["--setup-agent", "-y", *more], **kw)  # noqa: E731
        code, out, _ = go("--share-tasks", kind="package")
        text = self.step(a.WRITE_TASKS)[-1].decode()
        self.assertEqual(code, 0)
        self.assertIn("no command lines", out)
        self.assertEqual(text.splitlines()[1:],
                         ["[Service]", "ExecStart=", "ExecStart=/usr/bin/spark-smi --serve --share-tasks"])
        self.hand(a.TASKS_DROPIN_NAME, text)
        # a plain re-run keeps the choice, with the command of today's install
        self.assertEqual(go(kind="copy")[0], 0)
        self.assertIn(f"\nExecStart={a.LIBDIR}/spark-smi --serve --share-tasks\n",
                      self.step(a.WRITE_TASKS)[-1].decode())
        self.assertIn("can carry passwords", go("--share-tasks", "--share-args")[1])
        self.hand(a.TASKS_DROPIN_NAME, self.step(a.WRITE_TASKS)[-1].decode())
        go()
        self.assertIn("--share-tasks --share-args\n", self.step(a.WRITE_TASKS)[-1].decode())
        n = len(self.step(a.WRITE_TASKS))
        code, out, _ = go("--no-share-tasks")
        self.assertIn("no longer shared", out)
        self.assertEqual((code, len(self.step(a.WRITE_TASKS))), (0, n))
        self.assertIn((["rm", "-f", f"{self.dropins}/{a.TASKS_DROPIN_NAME}"], None), self.calls)

    def test_nothing_is_shared_unless_asked(self):
        self.assertEqual(self.go(["--setup-agent", "-y"])[0], 0)
        self.assertEqual(self.step(a.WRITE_TASKS), [])

    def test_a_command_set_by_hand_is_left_alone(self):
        self.hand("port.conf", "[Service]\nExecStart=\nExecStart=/usr/bin/spark-smi --serve 9100\n")
        with mock.patch.object(a, "_hand_exec", lambda: "/etc/x/port.conf"):
            code, _, err = self.go(["--setup-agent", "-y", "--share-tasks"])
        self.assertEqual((code, self.calls), (1, []))
        self.assertIn("/etc/x/port.conf", err)
        with mock.patch.object(a, "DROPIN_DIR", self.dropins):
            self.assertTrue(a._hand_exec().endswith("port.conf"))
            self.hand("port.conf", "[Service]\nEnvironment=X=1\n")
            self.assertIsNone(a._hand_exec())

    def test_remove_takes_the_sharing_too(self):
        self.hand(a.TASKS_DROPIN_NAME, "x")
        self.assertEqual(self.go(["--remove-agent", "-y"], kind="package")[0], 0)
        self.assertIn((["rm", "-rf", f"{self.dropins}/{a.TASKS_DROPIN_NAME}"], None), self.calls)

    def test_sharing_options_that_make_no_sense(self):
        for argv in (["--share-tasks"], ["--no-share-tasks"], ["--setup-agent", "--share-args"],
                     ["--setup-agent", "--share-tasks", "--no-share-tasks"], ["--remove-agent", "--share-tasks"]):
            self.assertEqual(self.go(argv)[0], 1, argv)
        self.assertEqual(self.calls, [])

    def test_options_that_need_setup(self):
        for argv in (["--token-from", "node-1"], ["--yes"], ["--tls"], ["--remove-agent", "--tls"], ["--remove-agent", "--token-from", "node-1"]):
            code, _, err = self.go(argv)
            self.assertEqual(code, 1)
            self.assertIn("--setup-agent", err)


class ShellSteps(unittest.TestCase):
    """The fixed shell text root runs, run for real on a scratch folder."""

    def sh(self, script, root, data=b""):
        for real in ("/usr/local/lib", "/etc/spark-smi", "/etc/systemd/system"):
            script = script.replace(real, root + real)
        subprocess.run(["sh", "-c", script], input=data, check=True)

    def test_install_twice_then_token_and_unit(self):
        with tempfile.TemporaryDirectory() as d:
            lib = d + a.LIBDIR
            os.makedirs(d + "/etc/systemd/system")
            for _ in range(2):      # the second run replaces the first
                self.sh(a.UNPACK, d, a.code_tar())
                self.sh(a.SWAP, d)
                self.assertTrue(os.access(lib + "/spark-smi", os.X_OK))
                self.assertEqual(os.listdir(d + a.LIB_PARENT), ["spark-smi"])
            self.sh(a.WRITE_TOKEN, d, b"tok\n")
            self.sh(a.WRITE_UNIT, d, b"[Unit]\n")
            self.sh(a.WRITE_TASKS, d, b"[Service]\n")
            self.assertEqual(os.listdir(d + a.DROPIN_DIR), [a.TASKS_DROPIN_NAME])
            self.assertEqual(os.stat(d + a.AGENT_TOKEN).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(d + "/etc/spark-smi").st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(d + a.UNIT_ETC).st_mode & 0o777, 0o644)


class ViewerDefault(unittest.TestCase):
    def test_default_file_only_when_nothing_is_set(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token")
            self.assertEqual(cluster.read_token({}, default=path), (None, None))
            with open(path, "w") as f:
                f.write(TOKEN + "\n")
            self.assertEqual(cluster.read_token({}, default=path), (TOKEN, "default"))
            self.assertEqual(cluster.read_token({"SPARK_SMI_TOKEN": "x"}, default=path), ("x", "env"))
            self.assertEqual(cluster.read_token({}), (None, None))   # --serve
            open(path, "w").close()
            with self.assertRaises(cluster.TokenError):
                cluster.read_token({}, default=path)


if __name__ == "__main__":
    unittest.main()

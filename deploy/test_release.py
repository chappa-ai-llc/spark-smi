"""Tests for deploy/release.py: python3 -m unittest discover -s deploy"""
import hashlib
import base64
import email
import io
import json
import os
import tarfile
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

import release

CHANGELOG = """# Changelog

## [1.2.0] — 2026-11-05

### Added

- Thing.

## [1.1.0] — 2026-01-01

- Older.

[1.1.0]: https://example.com/1.1.0
"""


REQUIREMENTS = """nvidia-ml-py==13.615.71 \\
    --hash=sha256:aaaa \\
    --hash=sha256:bbbb
    # via -r requirements.in
psutil==7.2.2 \\
    --hash=sha256:cccc
"""


def make_source(root, init="1.2.0", toml="1.2.0", badge="1.2.0", deb="1.2.0"):
    (root / "spark_smi").mkdir()
    (root / "spark_smi" / "__init__.py").write_text(f'VERSION = "{init}"\n')
    (root / "pyproject.toml").write_text(f'[project]\nversion = "{toml}"\n')
    (root / "README.md").write_text(f"![V](https://x/badge/version-{badge}-blue)\n"
                                    f"sudo apt install ./spark-smi_{deb}_all.deb\n")
    (root / "CHANGELOG.md").write_text(CHANGELOG)
    (root / "requirements.txt").write_text(REQUIREMENTS)
    (root / "LICENSE").write_text("MIT License\n\nCopyright (c) 2025 x\n")
    (root / "deploy" / "grafana").mkdir(parents=True)
    (root / release.DASHBOARD).write_text('{"uid": "spark-smi", "panels": [{"id": 1}]}\n')


def make_nvml_wheel(dest):
    with zipfile.ZipFile(dest / "nvidia_ml_py-13.615.71-py3-none-any.whl", "w") as z:
        z.writestr("pynvml.py", "# BSD\n")
        z.writestr("nvidia_ml_py-13.615.71.dist-info/METADATA",
                   "Name: nvidia-ml-py\nVersion: 13.615.71\n")


def metadata(version="1.2.0", extra="", ctype="text/markdown",
             body="# SPARK-SMI\n\nLong text.\n"):
    return ("Metadata-Version: 2.4\nName: spark-smi\n"
            f"Version: {version}\nSummary: A monitor\n"
            "License-Expression: MIT\nLicense-File: LICENSE\n"
            "Classifier: Programming Language :: Python :: 3\n"
            "Classifier: Topic :: System :: Monitoring\n"
            "Requires-Dist: psutil\n"
            "Project-URL: Homepage, https://example.com/spark-smi\n"
            f"Description-Content-Type: {ctype}\n{extra}\n{body}")


def make_dist(dist, version="1.2.0", wheel_version=None, meta=None):
    wv = wheel_version or version
    stem = f"spark_smi-{version}"
    meta = meta if meta is not None else metadata(wv)
    with zipfile.ZipFile(dist / f"{stem}-py3-none-any.whl", "w") as z:
        z.writestr("spark_smi/__init__.py", f'VERSION = "{wv}"\n')
        z.writestr("spark_smi/app.py", "def main():\n    return 0\n")
        z.writestr(f"{stem}.dist-info/METADATA", meta)
    with tarfile.open(dist / f"{stem}.tar.gz", "w:gz") as t:
        for name, data in ((f"{stem}/PKG-INFO", meta.encode()),
                           (f"{stem}/spark_smi.egg-info/PKG-INFO", b"Name: other\n")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))


class Changelog(unittest.TestCase):
    def test_takes_only_its_own_section(self):
        body = release.changelog_section(CHANGELOG, "1.2.0")
        self.assertIn("- Thing.", body)
        self.assertNotIn("Older", body)

    def test_last_section_drops_link_references(self):
        self.assertEqual(release.changelog_section(CHANGELOG, "1.1.0"), "- Older.")

    def test_missing_entry_fails(self):
        with self.assertRaises(release.ReleaseError):
            release.changelog_section(CHANGELOG, "9.9.9")

    def test_version_dots_are_literal(self):
        with self.assertRaises(release.ReleaseError):
            release.changelog_section(CHANGELOG, "1x2x0")


class Source(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)

    def test_agreeing_versions_pass(self):
        make_source(self.root)
        self.assertIn("Thing", release.check_source(self.root, "1.2.0"))

    def test_each_disagreeing_literal_fails(self):
        for kw in ({"init": "1.1.0"}, {"toml": "1.1.0"}, {"badge": "1.1.0"},
                   {"deb": "1.1.0"}):
            with self.subTest(kw), tempfile.TemporaryDirectory() as d:
                make_source(Path(d), **kw)
                with self.assertRaises(release.ReleaseError):
                    release.check_source(Path(d), "1.2.0")

    def test_bad_version_string_fails(self):
        make_source(self.root)
        with self.assertRaises(release.ReleaseError):
            release.check_source(self.root, "v1.2.0")


class PrivateReferences(unittest.TestCase):
    def test_each_kind_is_found(self):
        for text in ("at 10.1.2.3.", "`192.168.1.20:8817`", "172.31.0.1", "100.64.3.4",
                     "fe80::1", "[fd00:1::2]:8817", "on box.lan", "https://a.b.internal/x",
                     "spark-ab12.local.", "/home/alice/x", "(/Users/alice)",
                     "C:\\Users\\alice"):
            with self.subTest(text):
                found = release.private_references("ok\n" + text)
                self.assertEqual([f[0] for f in found], [2], found)

    def test_public_text_passes(self):
        for text in ("(#28)", "127.0.0.1:8817 and 0.0.0.0", "192.0.2.1", "2001:db8::1",
                     "::1", "`https://node-1` or gpu.example.com", "~/.local/share/spark-smi",
                     "/etc/spark-smi/token", "13.615.71", "at 12:30:45", "a::b",
                     "172.32.0.1", "homes.localized.example"):
            with self.subTest(text):
                self.assertEqual(release.private_references(text), [])

    def test_check_source_stops_and_says_where(self):
        with tempfile.TemporaryDirectory() as d:
            make_source(Path(d))
            log = Path(d) / "CHANGELOG.md"
            log.write_text(CHANGELOG.replace("- Thing.", "- Thing on 10.0.0.5."))
            with self.assertRaisesRegex(release.ReleaseError, r"line 3 .*10\.0\.0\.5"):
                release.check_source(Path(d), "1.2.0")

    def test_older_entries_do_not_stop_it(self):
        with tempfile.TemporaryDirectory() as d:
            make_source(Path(d))
            log = Path(d) / "CHANGELOG.md"
            log.write_text(CHANGELOG.replace("- Older.", "- Older on 10.0.0.5."))
            self.assertIn("Thing", release.check_source(Path(d), "1.2.0"))

    def test_this_repos_changelog_is_clean(self):
        text = (release.REPO / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertEqual(release.private_references(text), [])


class Tokens(unittest.TestCase):
    def test_unset_fails(self):
        with mock.patch.dict(os.environ, clear=True), \
                self.assertRaises(release.ReleaseError):
            release.read_token("PYPI_TOKEN_FILE")

    def test_missing_file_fails(self):
        with mock.patch.dict(os.environ, {"PYPI_TOKEN_FILE": "/nonexistent/t"}), \
                self.assertRaises(release.ReleaseError):
            release.read_token("PYPI_TOKEN_FILE")

    def test_empty_file_fails_and_good_file_is_stripped(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t"
            p.write_text("\n")
            with mock.patch.dict(os.environ, {"X": str(p)}):
                with self.assertRaises(release.ReleaseError):
                    release.read_token("X")
                p.write_text("pypi-abc\n")
                self.assertEqual(release.read_token("X"), "pypi-abc")


class Dist(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dist = Path(d.name)

    def test_good_dist_passes(self):
        make_dist(self.dist)
        self.assertEqual(len(release.check_dist(self.dist, "1.2.0")), 2)

    def test_wheel_with_other_version_inside_fails(self):
        make_dist(self.dist, wheel_version="1.1.0")
        with self.assertRaises(release.ReleaseError):
            release.check_dist(self.dist, "1.2.0")

    def test_stray_file_set_fails(self):
        make_dist(self.dist)
        make_dist(self.dist, version="1.1.0")
        with self.assertRaises(release.ReleaseError):
            release.check_dist(self.dist, "1.2.0")


class Fields(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dist = Path(d.name)

    def files(self, **kw):
        make_dist(self.dist, **kw)
        return sorted(self.dist.iterdir())

    def test_wheel_and_sdist_fields(self):
        wheel, sdist = self.files()
        for path, ftype, pyv in ((wheel, "bdist_wheel", "py3"),
                                 (sdist, "sdist", "source")):
            with self.subTest(path.name):
                fields = release.upload_fields(path)
                meta = dict(fields)
                self.assertEqual(fields[:2], [(":action", "file_upload"),
                                              ("protocol_version", "1")])
                self.assertEqual((meta["filetype"], meta["pyversion"]), (ftype, pyv))
                self.assertEqual(meta["sha256_digest"],
                                 hashlib.sha256(path.read_bytes()).hexdigest())
                self.assertEqual(meta["name"], "spark-smi")
                self.assertEqual(meta["license_expression"], "MIT")
                self.assertEqual(meta["description"], "# SPARK-SMI\n\nLong text.\n")
                self.assertEqual([v for k, v in fields if k == "classifiers"],
                                 ["Programming Language :: Python :: 3",
                                  "Topic :: System :: Monitoring"])
                self.assertEqual([v for k, v in fields if k == "project_urls"],
                                 ["Homepage, https://example.com/spark-smi"])
                self.assertEqual([k for k, _ in fields].count("name"), 1)

    def test_unknown_field_stops_the_release(self):
        wheel, _ = self.files(meta=metadata(extra="X-Surprise: yes\n"))
        with self.assertRaises(release.ReleaseError):
            release.upload_fields(wheel)

    def test_folded_header_is_unfolded(self):
        wheel, _ = self.files(meta=metadata(extra="License: MIT\n        line two\n"))
        self.assertEqual(dict(release.upload_fields(wheel))["license"],
                         "MIT\nline two")

    def test_good_metadata_passes(self):
        release.check_metadata(self.files(), "1.2.0")

    def test_bad_metadata_fails(self):
        for kw in ({"meta": metadata(ctype="text/x-rst")},
                   {"meta": metadata(body="")},
                   {"meta": metadata(version="1.1.0")}):
            with self.subTest(kw), tempfile.TemporaryDirectory() as d:
                make_dist(Path(d), **kw)
                with self.assertRaises(release.ReleaseError):
                    release.check_metadata(sorted(Path(d).iterdir()), "1.2.0")


class Multipart(unittest.TestCase):
    def test_round_trips_through_a_mime_parser(self):
        content = bytes(range(256)) * 4
        body, ctype = release.multipart(
            [("name", "spark-smi"), ("classifiers", "A"), ("classifiers", "B"),
             ("summary", "ünïcode")], "f.whl", content)
        msg = email.message_from_bytes(
            f"Content-Type: {ctype}\r\n\r\n".encode() + body)
        parts = [(p.get_param("name", header="content-disposition"),
                  p.get_payload(decode=True)) for p in msg.get_payload()]
        self.assertEqual(parts[:4], [("name", b"spark-smi"), ("classifiers", b"A"),
                                     ("classifiers", b"B"),
                                     ("summary", "ünïcode".encode())])
        self.assertEqual(parts[4], ("content", content))
        self.assertEqual(msg.get_payload()[4].get_filename(), "f.whl")


class Upload(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        make_dist(Path(d.name))
        self.wheel = next(Path(d.name).glob("*.whl"))

    def upload(self, *responses):
        opener = mock.Mock()
        opener.open.side_effect = list(responses)
        with mock.patch("urllib.request.build_opener", return_value=opener) as b:
            try:
                release.pypi_upload("pypi-tok", self.wheel, url="https://u/legacy/",
                                    tries=3, wait=0)
            finally:
                self.handlers = b.call_args[0]
                self.reqs = [c[0][0] for c in opener.open.call_args_list]

    @staticmethod
    def http(code):
        return urllib.error.HTTPError("https://u/legacy/", code, "x", {},
                                      io.BytesIO(b"why"))

    def test_request_shape(self):
        self.upload(io.BytesIO(b""))
        req = self.reqs[0]
        self.assertEqual((req.full_url, req.get_method()), ("https://u/legacy/", "POST"))
        self.assertEqual(req.get_header("Authorization"), "Basic " +
                         base64.b64encode(b"__token__:pypi-tok").decode())
        self.assertTrue(req.get_header("Content-type").startswith("multipart/form-data"))
        self.assertIn(self.wheel.read_bytes(), req.data)
        self.assertNotIn(b"pypi-tok", req.data)
        self.assertIn(release._NoRedirect, self.handlers)

    def test_server_error_is_retried(self):
        self.upload(self.http(503), urllib.error.URLError("reset"), io.BytesIO(b""))
        self.assertEqual(len(self.reqs), 3)

    def test_refusal_is_not_retried(self):
        with self.assertRaises(release.ReleaseError) as e:
            self.upload(self.http(403))
        self.assertEqual(len(self.reqs), 1)
        self.assertIn("HTTP 403: why", str(e.exception))

    def test_gives_up_after_the_last_try(self):
        with self.assertRaises(release.ReleaseError):
            self.upload(self.http(502), self.http(502), self.http(502))
        self.assertEqual(len(self.reqs), 3)

    def test_redirects_are_not_followed(self):
        self.assertIsNone(release._NoRedirect().redirect_request(
            None, None, 301, "Moved", {}, "https://elsewhere/"))


class VerifyPypi(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.file = Path(d.name) / "a.whl"
        self.file.write_bytes(b"built")
        self.want = {"a.whl": hashlib.sha256(b"built").hexdigest()}

    def test_waits_for_the_index_to_catch_up(self):
        with mock.patch.object(release, "pypi_files", side_effect=[None, self.want]) as m:
            release.verify_pypi([self.file], "1.2.0", tries=3, wait=0)
        self.assertEqual(m.call_count, 2)

    def test_other_bytes_fail(self):
        with mock.patch.object(release, "pypi_files", return_value={"a.whl": "00"}), \
                self.assertRaises(release.ReleaseError):
            release.verify_pypi([self.file], "1.2.0", tries=2, wait=0)

    def test_network_errors_are_retried(self):
        side = [urllib.error.URLError("down"), self.want]
        with mock.patch.object(release, "pypi_files", side_effect=side):
            release.verify_pypi([self.file], "1.2.0", tries=2, wait=0)


class GithubRelease(unittest.TestCase):
    def test_request_shape(self):
        resp = io.BytesIO(b'{"html_url": "https://g/r"}')
        with mock.patch("urllib.request.urlopen", return_value=resp) as m:
            page = release.github_release("tok", "1.2.0", "notes", repo="o/r")
        self.assertEqual(page["html_url"], "https://g/r")
        req = m.call_args[0][0]
        self.assertEqual(req.full_url, "https://api.github.com/repos/o/r/releases")
        self.assertEqual(req.get_header("Authorization"), "Bearer tok")
        self.assertEqual(json.loads(req.data), {
            "tag_name": "v1.2.0", "name": "SPARK-SMI 1.2.0",
            "body": "notes", "make_latest": "false"})

    def test_make_latest_patches_the_release(self):
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(b"{}")) as m:
            release.make_latest("tok", {"url": "https://api/r/1"})
        req = m.call_args[0][0]
        self.assertEqual((req.full_url, req.get_method()), ("https://api/r/1", "PATCH"))
        self.assertEqual(json.loads(req.data), {"make_latest": "true"})


class DebAsset(unittest.TestCase):
    def test_upload_request_shape(self):
        with tempfile.TemporaryDirectory() as d:
            deb = Path(d) / "spark-smi_1.2.0_all.deb"
            deb.write_bytes(b"!<arch>\n")
            resp = io.BytesIO(b'{"browser_download_url": "https://g/d"}')
            with mock.patch("urllib.request.urlopen", return_value=resp) as m:
                got = release.upload_asset("tok", {"upload_url":
                    "https://uploads.github.com/repos/o/r/releases/7/assets{?name,label}"}, deb)
        self.assertEqual(got["browser_download_url"], "https://g/d")
        req = m.call_args[0][0]
        self.assertEqual(req.full_url, "https://uploads.github.com/repos/o/r/releases/7/"
                                       "assets?name=spark-smi_1.2.0_all.deb")
        self.assertEqual(req.get_header("Content-type"), "application/vnd.debian.binary-package")
        self.assertEqual(req.data, b"!<arch>\n")

    def test_dashboard_goes_up_as_json(self):
        with tempfile.TemporaryDirectory() as d:
            dash = Path(d) / "spark-smi-grafana.json"
            dash.write_text("{}")
            resp = io.BytesIO(b"{}")
            with mock.patch("urllib.request.urlopen", return_value=resp) as m:
                release.upload_asset("tok", {"upload_url": "https://u/a{?name,label}"},
                                     dash, "application/json")
        req = m.call_args[0][0]
        self.assertEqual(req.full_url, "https://u/a?name=spark-smi-grafana.json")
        self.assertEqual(req.get_header("Content-type"), "application/json")

    def test_verify_reads_githubs_digest_or_size(self):
        good = hashlib.sha256(b"deb").hexdigest()
        release.verify_asset({"digest": f"sha256:{good}", "size": 3, "state": "uploaded"}, good, 3)
        release.verify_asset({"size": 3}, good, 3)          # an API without digest
        for bad in ({"digest": "sha256:00", "size": 3}, {"size": 4},
                    {"digest": f"sha256:{good}", "state": "starter"}):
            with self.subTest(bad), self.assertRaises(release.ReleaseError):
                release.verify_asset(bad, good, 3)

    def test_dashboard_is_checked_before_anything_runs(self):
        for text in (None, "{not json", '{"uid": "x", "panels": []}', "[]"):
            with self.subTest(text), tempfile.TemporaryDirectory() as d, \
                    mock.patch.object(release, "REPO", Path(d)), \
                    mock.patch.object(release, "run") as run:
                make_source(Path(d))
                if text is None:
                    (Path(d) / release.DASHBOARD).unlink()
                else:
                    (Path(d) / release.DASHBOARD).write_text(text)
                with self.assertRaisesRegex(release.ReleaseError, "spark-smi-grafana.json"):
                    release.release("1.2.0", dry_run=True)
                run.assert_not_called()


class ReleaseOrder(unittest.TestCase):
    def test_real_run_stops_when_already_on_pypi(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(release, "REPO", Path(d)), \
                mock.patch.object(release, "pypi_files", return_value={"x": "y"}), \
                mock.patch.object(release, "read_token", return_value="t"), \
                mock.patch.object(release, "run") as run:
            make_source(Path(d))
            with self.assertRaises(release.ReleaseError):
                release.release("1.2.0", dry_run=False)
            run.assert_not_called()

    def test_real_run_needs_both_tokens_before_anything_runs(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(release, "REPO", Path(d)), \
                mock.patch.dict(os.environ, clear=True), \
                mock.patch.object(release, "run") as run:
            make_source(Path(d))
            with self.assertRaises(release.ReleaseError):
                release.release("1.2.0", dry_run=False)
            run.assert_not_called()

    def real_run(self, verify=None, asset_error=None, dash_error=None, apt=False):
        """A real run with no network or tools: returns the commands and calls."""
        calls, cmds, uploads = [], [], []

        def fake_run(*cmd, env=None, cwd=None):
            cmds.append(([str(c) for c in cmd], env))
            if "build" in cmd:
                make_dist(Path(cmd[cmd.index("--outdir") + 1]).absolute())
            if "download" in cmd:
                make_nvml_wheel(Path(cmd[cmd.index("--dest") + 1]))

        def fake_upload(token, path):
            calls.append("upload")
            uploads.append((token, Path(path).name))

        def fake_page(token, version, body):
            calls.append("page")
            self.notes = body
            return {"html_url": "https://g/r", "upload_url": "https://u/a{?name,label}"}

        def fake_asset(token, page, path, ctype=release.DEB_TYPE):
            calls.append(f"asset {Path(path).name}")
            if asset_error and path.name.endswith(".deb"):
                raise asset_error
            if dash_error and path.name.endswith(".json"):
                raise dash_error
            return {"browser_download_url": "https://g/d"}

        def fake_key():
            if apt == "no key":
                raise release.aptrepo.AptError("no key")
            return "k"

        def fake_apt(deb, version, out, key):
            made = [Path(out) / "Packages", Path(out) / "InRelease"]
            for path in made:
                path.write_text("x")
            return made

        def fake_verify(*a):
            calls.append("verify")
            if verify:
                raise verify

        def fake_copy(src, dst, ignore=None):
            Path(dst).mkdir()

        def fake_make_dist_dir(*cmd, **kw):
            if "--outdir" in cmd:
                Path(cmd[cmd.index("--outdir") + 1]).mkdir()
            fake_run(*cmd, **kw)

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(release, "REPO", Path(d)), \
                mock.patch.object(release, "pypi_files", return_value=None), \
                mock.patch.object(release, "read_token",
                                  side_effect=lambda n: f"secret-{n}"), \
                mock.patch.object(release, "run", side_effect=fake_make_dist_dir), \
                mock.patch.object(release, "pypi_upload", side_effect=fake_upload), \
                mock.patch.object(release, "github_release", side_effect=fake_page), \
                mock.patch.object(release, "verify_pypi", side_effect=fake_verify), \
                mock.patch.object(release, "upload_asset", side_effect=fake_asset), \
                mock.patch.object(release, "verify_asset"), \
                mock.patch.object(release, "make_latest", side_effect=lambda *a: calls.append("latest")), \
                mock.patch.object(release.aptrepo, "enabled", return_value=apt), \
                mock.patch.object(release.aptrepo, "key_file", side_effect=fake_key), \
                mock.patch.object(release.aptrepo, "build", side_effect=fake_apt), \
                mock.patch("shutil.which", return_value=None), \
                mock.patch("shutil.copytree", side_effect=fake_copy):
            make_source(Path(d))
            try:
                release.release("1.2.0", dry_run=False)
            except release.ReleaseError as e:
                calls.append(f"failed: {e}")
        self.uploads = uploads
        return calls, cmds

    DEB = "asset spark-smi_1.2.0_all.deb"
    DASH = "asset spark-smi-grafana.json"

    def test_upload_then_page_then_deb_then_verify(self):
        calls, _ = self.real_run()
        self.assertEqual(calls, ["upload", "upload", "page", self.DEB, self.DASH, "latest", "verify"])
        self.assertIn("sudo apt install ./spark-smi_1.2.0_all.deb", self.notes)
        self.assertIn("### Grafana dashboard", self.notes)
        self.assertRegex(self.notes, r"SHA-256 `[0-9a-f]{64}`")

    def test_page_is_made_even_when_verify_fails(self):
        calls, _ = self.real_run(verify=release.ReleaseError("bad"))
        self.assertEqual(calls, ["upload", "upload", "page", self.DEB, self.DASH, "latest", "verify",
                                 "failed: bad"])

    def test_failed_deb_upload_still_verifies_pypi_then_fails(self):
        calls, _ = self.real_run(asset_error=release.ReleaseError("asset"))
        self.assertEqual(calls, ["upload", "upload", "page", self.DEB, self.DASH, "verify",
                                 "failed: asset"])

    def test_failed_dashboard_upload_still_verifies_pypi_then_fails(self):
        calls, _ = self.real_run(dash_error=release.ReleaseError("dash"))
        self.assertEqual(calls, ["upload", "upload", "page", self.DEB, self.DASH, "verify",
                                 "failed: dash"])

    def test_apt_files_go_up_before_latest(self):
        calls, _ = self.real_run(apt=True)
        self.assertEqual(calls, ["upload", "upload", "page", self.DEB, self.DASH, "asset Packages",
                                 "asset InRelease", "latest", "verify"])

    def test_a_missing_key_stops_before_anything_is_published(self):
        calls, _ = self.real_run(apt="no key")
        self.assertEqual(calls, ["failed: apt repository: no key"])

    def test_nvml_wheel_is_fetched_by_hash(self):
        _, cmds = self.real_run()
        dl = [c for c, _ in cmds if "download" in c][0]
        self.assertIn("--require-hashes", dl)
        self.assertEqual(Path(dl[dl.index("-r") + 1]).name, "nvml-requirements.txt")

    def test_nvml_requirement_takes_only_its_block(self):
        got = release.nvml_requirement(REQUIREMENTS)
        self.assertTrue(got.startswith("nvidia-ml-py==13.615.71"))
        self.assertIn("sha256:bbbb", got)
        self.assertNotIn("psutil", got)
        with self.assertRaises(release.ReleaseError):
            release.nvml_requirement("nvidia-ml-py==1.0\n")

    def test_only_the_upload_sees_the_pypi_token(self):
        _, cmds = self.real_run()
        self.assertEqual(self.uploads, [
            ("secret-PYPI_TOKEN_FILE", "spark_smi-1.2.0-py3-none-any.whl"),
            ("secret-PYPI_TOKEN_FILE", "spark_smi-1.2.0.tar.gz")])
        self.assertFalse([c for c, _ in cmds if any("secret" in a for a in c)])
        self.assertFalse([c for c, env in cmds if env])
        self.assertFalse([c for c, _ in cmds if "twine" in c])


if __name__ == "__main__":
    unittest.main()

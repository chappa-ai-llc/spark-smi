#!/usr/bin/env python3
"""Publish one spark-smi release to PyPI and GitHub.

A release runner calls this on a vX.Y.Z tag and tries each tag once. PyPI
versions are immutable, so every check that can fail runs before the upload;
a failure after it needs a new version, never a re-tag.

    deploy/release.py VERSION             the real release
    deploy/release.py VERSION --dry-run   everything up to the upload
    deploy/release.py VERSION --dry-run --deb-out DIR   and keep the .deb

Besides the wheel and sdist for PyPI, each release attaches a Debian
package to its GitHub release (deploy/debpkg.py): spark-smi_X.Y.Z_all.deb,
built from the same wheel, for systems whose Python refuses pip (PEP 668),
and the Grafana dashboard (deploy/grafana/spark-smi-grafana.json, #24).

Needs PYPI_TOKEN_FILE and GITHUB_TOKEN_FILE, each the path of a file holding
one token. Standard library only. The build tools (build, setuptools, wheel,
all pure Python) go into a throwaway venv, pinned by hash. The upload itself is
done here, over PyPI's upload API, because the release runner has no temp
directory that may execute files, and twine's native dependencies cannot load
there (issue #6).

Optional settings, for a fork or a test index:
    RELEASE_GITHUB_REPO      owner/name of the GitHub repo (default chappa-ai-llc/spark-smi)
    RELEASE_PYPI_UPLOAD_URL  upload endpoint (default https://upload.pypi.org/legacy/)
    RELEASE_PYPI_JSON_URL    JSON API base (default https://pypi.org/pypi)
"""
import argparse
import base64
import email.parser
import email.policy
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import tarfile
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import aptrepo
import debpkg

REPO = Path(__file__).resolve().parent.parent
LOCK = REPO / "deploy" / "requirements-release.txt"
DASHBOARD = Path("deploy") / "grafana" / "spark-smi-grafana.json"
DEB_TYPE = "application/vnd.debian.binary-package"
PROJECT = "spark-smi"
GITHUB_REPO = os.environ.get("RELEASE_GITHUB_REPO", "chappa-ai-llc/spark-smi")
PYPI_UPLOAD_URL = os.environ.get("RELEASE_PYPI_UPLOAD_URL",
                                 "https://upload.pypi.org/legacy/")
PYPI_JSON_URL = os.environ.get("RELEASE_PYPI_JSON_URL",
                               "https://pypi.org/pypi").rstrip("/")
USER_AGENT = "spark-smi-release (+https://github.com/chappa-ai-llc/spark-smi)"
HTTP_TIMEOUT = 30
UPLOAD_TIMEOUT = 300
UPLOAD_TRIES = 3
UPLOAD_WAIT = 10

# Core metadata header -> upload form field, as twine sends them
# (twine/package.py, _RAW_TO_PACKAGE_METADATA). Every value of a multi-use
# header is sent as its own form field of the same name. A header outside
# these two maps stops the release before anything is uploaded.
SINGLE_FIELDS = {
    "metadata-version": "metadata_version", "name": "name",
    "version": "version", "summary": "summary", "keywords": "keywords",
    "home-page": "home_page", "download-url": "download_url",
    "author": "author", "author-email": "author_email",
    "maintainer": "maintainer", "maintainer-email": "maintainer_email",
    "license": "license", "license-expression": "license_expression",
    "requires-python": "requires_python",
    "description-content-type": "description_content_type",
    "description": "description",
}
MULTI_FIELDS = {
    "platform": "platform", "supported-platform": "supported_platform",
    "classifier": "classifiers", "requires": "requires",
    "provides": "provides", "obsoletes": "obsoletes",
    "requires-dist": "requires_dist", "provides-dist": "provides_dist",
    "obsoletes-dist": "obsoletes_dist",
    "requires-external": "requires_external", "project-url": "project_urls",
    "provides-extra": "provides_extra", "dynamic": "dynamic",
    "license-file": "license_file",
}
VERIFY_TRIES = 10
VERIFY_WAIT = 15


class ReleaseError(Exception):
    pass


def literal(path, pattern):
    """First group of pattern in a file, or a ReleaseError naming the file."""
    m = re.search(pattern, Path(path).read_text(encoding="utf-8"), re.M)
    if not m:
        raise ReleaseError(f"no version found in {path}")
    return m.group(1)


def changelog_section(text, version):
    """The body of the CHANGELOG entry for version, without its heading."""
    m = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## |\Z)",
                  text, re.M | re.S)
    if not m:
        raise ReleaseError(f"CHANGELOG.md has no entry for {version}")
    lines = [l for l in m.group(1).splitlines()
             if not re.match(r"\[[^\]]+\]: ", l)]
    body = "\n".join(lines).strip()
    if not body:
        raise ReleaseError(f"CHANGELOG.md entry for {version} is empty")
    return body


# What the public notes must not carry (#29). Patterns only: a list of real
# private names would itself be public here. This repo's issue numbers are
# public and stay allowed.
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\w)")
IPV6 = re.compile(r"(?<![\w:.])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![\w:])", re.I)
INTERNAL_HOST = re.compile(r"\b[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?"
                           r"\.(?:local|lan|internal|corp|localdomain|home\.arpa)"
                           r"(?![\w-]|\.\w)", re.I)
HOME_PATH = re.compile(r"(?<![\w.~-])/(?:home|Users)/[\w.-]+|\b[a-z]:\\Users\\[\w.-]+", re.I)
PRIVATE_NETS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
    "100.64.0.0/10", "fc00::/7", "fe80::/10")]


def private_references(text):
    """[(line number in text, what it is, the match)] for each internal
    address, internal host name and home path."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        for m in (*IPV4.finditer(line), *IPV6.finditer(line)):
            try:
                ip = ipaddress.ip_address(m.group(0))
            except ValueError:
                continue
            if any(ip in net for net in PRIVATE_NETS):
                out.append((n, "private address", m.group(0)))
        out += [(n, "internal host name", m.group(0)) for m in INTERNAL_HOST.finditer(line)]
        out += [(n, "home path", m.group(0)) for m in HOME_PATH.finditer(line)]
    return out


def check_notes(notes, version):
    """Stop the release when its public notes name something private."""
    found = private_references(notes)
    if found:
        raise ReleaseError(
            f"CHANGELOG.md entry for {version} has private references: "
            + "; ".join(f"line {n} of the entry: {what} {text!r}" for n, what, text in found)
            + ". Use placeholders such as node-1, example.com, 192.0.2.1 or ~")
    return notes


def check_source(root, version):
    """The tag, both version literals, the README badge and the README's
    .deb install line must all agree, and the notes name nothing private."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ReleaseError(f"not a release version: {version!r}")
    found = {
        "spark_smi/__init__.py": literal(root / "spark_smi" / "__init__.py",
                                         r'^VERSION = "([^"]+)"'),
        "pyproject.toml": literal(root / "pyproject.toml",
                                  r'^version = "([^"]+)"'),
        "README.md badge": literal(root / "README.md",
                                   r"badge/version-([0-9.]+)-"),
    }
    debs = sorted(set(re.findall(r"spark-smi_([0-9.]+)_all\.deb",
                                 (root / "README.md").read_text(encoding="utf-8"))))
    found["README.md .deb lines"] = debs[0] if debs == [version] else (debs or "missing")
    wrong = {k: v for k, v in found.items() if v != version}
    if wrong:
        raise ReleaseError(f"version is not {version} in: {wrong}")
    return check_notes(changelog_section(
        (root / "CHANGELOG.md").read_text(encoding="utf-8"), version), version)


def read_token(env_name):
    path = os.environ.get(env_name)
    if not path:
        raise ReleaseError(f"{env_name} is not set")
    try:
        token = Path(path).read_text(encoding="utf-8").strip()
    except OSError as e:
        raise ReleaseError(f"{env_name}: cannot read the file: {e.strerror}")
    if not token:
        raise ReleaseError(f"{env_name}: the file is empty")
    return token


def run(*cmd, env=None, cwd=None):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, env=env, cwd=cwd)


def check_dist(dist, version):
    """Exactly one wheel and one sdist, and the wheel carries this version."""
    stem = f"{PROJECT.replace('-', '_')}-{version}"
    wheels = sorted(dist.glob("*.whl"))
    sdists = sorted(dist.glob("*.tar.gz"))
    if [p.name for p in wheels] != [f"{stem}-py3-none-any.whl"] or \
            [p.name for p in sdists] != [f"{stem}.tar.gz"]:
        raise ReleaseError(f"unexpected files in dist: "
                           f"{sorted(p.name for p in dist.iterdir())}")
    with zipfile.ZipFile(wheels[0]) as z:
        init = z.read("spark_smi/__init__.py").decode("utf-8")
        meta = z.read(f"{stem}.dist-info/METADATA").decode("utf-8")
    if f'VERSION = "{version}"' not in init:
        raise ReleaseError("the wheel's spark_smi/__init__.py has another VERSION")
    if f"\nVersion: {version}\n" not in meta:
        raise ReleaseError("the wheel's METADATA has another Version")
    return wheels + sdists


def dist_metadata(path):
    """The core metadata of a wheel (METADATA) or sdist (PKG-INFO)."""
    path = Path(path)
    if path.name.endswith(".whl"):
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist()
                     if re.fullmatch(r"[^/]+\.dist-info/METADATA", n)]
            raw = z.read(names[0]) if len(names) == 1 else None
    elif path.name.endswith(".tar.gz"):
        with tarfile.open(path) as t:
            names = [m for m in t.getmembers()
                     if re.fullmatch(r"[^/]+/PKG-INFO", m.name) and m.isfile()]
            raw = t.extractfile(names[0]).read() if len(names) == 1 else None
    else:
        raise ReleaseError(f"not a wheel or sdist: {path.name}")
    if raw is None:
        raise ReleaseError(f"{path.name}: no single metadata file")
    return email.parser.Parser(policy=email.policy.compat32).parsestr(
        raw.decode("utf-8"))


def upload_fields(path):
    """The form fields PyPI's upload API takes for one file, file excluded."""
    path = Path(path)
    msg = dist_metadata(path)
    fields = []
    for key, value in msg.items():
        k = key.lower()
        # Folded header lines (a long License text) come back as one value.
        value = re.sub(r"\r?\n[ \t]+", "\n", value).strip()
        if k in SINGLE_FIELDS:
            if any(f == SINGLE_FIELDS[k] for f, _ in fields):
                raise ReleaseError(f"{path.name}: {key} appears twice")
            fields.append((SINGLE_FIELDS[k], value))
        elif k in MULTI_FIELDS:
            fields.append((MULTI_FIELDS[k], value))
        else:
            raise ReleaseError(f"{path.name}: unknown metadata field {key!r}")
    body = msg.get_payload()
    if body and body.strip():
        if any(f == "description" for f, _ in fields):
            raise ReleaseError(f"{path.name}: description in header and body")
        fields.append(("description", body))
    meta = dict(fields)
    for need in ("metadata_version", "name", "version"):
        if need not in meta:
            raise ReleaseError(f"{path.name}: metadata has no {need}")
    if path.name.endswith(".whl"):
        filetype, pyversion = "bdist_wheel", path.name[:-4].split("-")[-3]
    else:
        filetype, pyversion = "sdist", "source"
    fields = [(f, v) for f, v in fields if f != "name"]
    fields[:0] = [
        (":action", "file_upload"), ("protocol_version", "1"),
        ("name", re.sub(r"[^A-Za-z0-9.]+", "-", meta["name"])),
        ("filetype", filetype), ("pyversion", pyversion),
        ("sha256_digest", hashlib.sha256(path.read_bytes()).hexdigest()),
    ]
    return fields


def check_metadata(files, version):
    """What PyPI needs to accept and render the files, checked before upload.

    Stands in for `twine check --strict`: the same name and version in every
    file, a summary, and a Markdown long description PyPI renders as such.
    """
    for path in files:
        meta = dict(upload_fields(path))
        found = (meta["name"].lower(), meta["version"])
        if found != (PROJECT, version):
            raise ReleaseError(f"{path.name}: metadata says {found}")
        if not meta.get("summary"):
            raise ReleaseError(f"{path.name}: metadata has no summary")
        if not meta.get("description", "").strip():
            raise ReleaseError(f"{path.name}: metadata has no long description")
        ctype = meta.get("description_content_type", "")
        if not ctype.startswith("text/markdown"):
            raise ReleaseError(f"{path.name}: long description type is "
                               f"{ctype or 'unset'}, not text/markdown")


def multipart(fields, filename, content):
    """A multipart/form-data body: the fields, then the file as `content`."""
    while True:
        boundary = secrets.token_hex(16)
        if boundary.encode() not in content and \
                not any(boundary in v for _, v in fields):
            break
    parts = []
    for name, value in fields:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; '
                     f'name="{name}"\r\n\r\n'.encode("utf-8")
                     + value.encode("utf-8") + b"\r\n")
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; '
                 f'name="content"; filename="{filename}"\r\n'
                 f'Content-Type: application/octet-stream\r\n\r\n'
                 .encode("utf-8") + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirected upload fails instead of being resent as a GET elsewhere."""

    def redirect_request(self, *args, **kwargs):
        return None


def pypi_upload(token, path, url=None, tries=UPLOAD_TRIES, wait=UPLOAD_WAIT):
    """Upload one file. A server error is retried: PyPI answers 200 to a
    second upload of the very same bytes, so a retry cannot double-publish."""
    path = Path(path)
    body, ctype = multipart(upload_fields(path), path.name, path.read_bytes())
    auth = base64.b64encode(f"__token__:{token}".encode("utf-8")).decode("ascii")
    opener = urllib.request.build_opener(_NoRedirect)
    for attempt in range(1, tries + 1):
        req = urllib.request.Request(
            url or PYPI_UPLOAD_URL, data=body, method="POST",
            headers={"Authorization": f"Basic {auth}", "Content-Type": ctype,
                     "User-Agent": USER_AGENT})
        print(f"uploading {path.name} (try {attempt} of {tries})", flush=True)
        try:
            with opener.open(req, timeout=UPLOAD_TIMEOUT):
                return
        except urllib.error.HTTPError as e:
            detail = f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}"
            if e.code < 500:
                raise ReleaseError(f"PyPI refused {path.name}: {detail}")
        except (urllib.error.URLError, OSError) as e:
            detail = str(e)
        print(f"upload failed: {detail}", flush=True)
        if attempt < tries:
            time.sleep(wait)
    raise ReleaseError(f"PyPI upload of {path.name} failed: {detail}")


def pypi_files(version):
    """{filename: sha256} PyPI holds for version, or None if it has none."""
    url = f"{PYPI_JSON_URL}/{PROJECT}/{version}/json"
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return {u["filename"]: u["digests"]["sha256"] for u in data["urls"]}


def verify_pypi(files, version, tries=VERIFY_TRIES, wait=VERIFY_WAIT):
    """PyPI must hold exactly the bytes we built. Its index lags the upload."""
    want = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    for attempt in range(tries):
        try:
            got = pypi_files(version)
        except (urllib.error.URLError, OSError) as e:
            print(f"PyPI check failed: {e}", flush=True)
            got = None
        if got == want:
            return
        if attempt < tries - 1:
            time.sleep(wait)
    raise ReleaseError(f"PyPI does not show the built files: want {want}, got {got}")


def github_release(token, version, body, repo=GITHUB_REPO):
    """Publish the GitHub release for the existing tag. It is not Latest
    until make_latest(), so apt and the "latest" links never meet a release
    whose files are still being attached (#41).
    Returns GitHub's release object (html_url, upload_url, ...)."""
    payload = {"tag_name": f"v{version}", "name": f"SPARK-SMI {version}",
               "body": body, "make_latest": "false"}
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases",
        data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise ReleaseError(f"GitHub release failed: HTTP {e.code}: "
                           f"{e.read().decode('utf-8', 'replace')[:300]}")


def make_latest(token, page):
    """Mark the release Latest, once its files are attached."""
    req = urllib.request.Request(
        page["url"], data=json.dumps({"make_latest": "true"}).encode("utf-8"), method="PATCH",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise ReleaseError(f"GitHub did not mark the release Latest: HTTP {e.code}: "
                           f"{e.read().decode('utf-8', 'replace')[:300]}")


def upload_asset(token, page, path, ctype=DEB_TYPE):
    """Attach a file to the release `page` (github_release's result)."""
    path = Path(path)
    url = re.sub(r"\{.*\}$", "", page["upload_url"]) + f"?name={path.name}"
    req = urllib.request.Request(
        url, data=path.read_bytes(), method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=UPLOAD_TIMEOUT) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise ReleaseError(f"{path.name}: asset upload failed: HTTP {e.code}: "
                           f"{e.read().decode('utf-8', 'replace')[:300]}")


def verify_asset(asset, sha256, size, what=".deb"):
    """GitHub's own record of the attached file must match the built one:
    its SHA-256 `digest` where the API gives one, else its size. (Reading
    the API answer avoids the asset download host, which the release
    runner may not reach.)"""
    digest = asset.get("digest")
    if digest:
        if digest != f"sha256:{sha256}":
            raise ReleaseError(f"GitHub holds another {what}: {digest}")
    elif asset.get("size") != size:
        raise ReleaseError(f"GitHub holds a {what} of {asset.get('size')} bytes, "
                           f"built {size}")
    if asset.get("state", "uploaded") != "uploaded":
        raise ReleaseError(f"the {what} upload is {asset.get('state')}")


def check_dashboard(root):
    """The Grafana dashboard: JSON with panels, checked before any upload."""
    path = root / DASHBOARD
    try:
        dash = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ReleaseError(f"{DASHBOARD}: {e}")
    if not isinstance(dash, dict) or not dash.get("panels") or not dash.get("uid"):
        raise ReleaseError(f"{DASHBOARD}: not a dashboard with a uid and panels")
    return path


def nvml_requirement(text):
    """The nvidia-ml-py entry of requirements.txt, hashes and all."""
    m = re.search(r"^nvidia-ml-py==\S+(?:[ \t]*\\\n[ \t]+--hash=\S+)+", text, re.M)
    if not m:
        raise ReleaseError("requirements.txt has no hash-pinned nvidia-ml-py")
    return m.group(0) + "\n"


def build_package(py, tmp, wheel, version, root=None):
    """The .deb for this release, from the built wheel plus the hash-pinned
    nvidia-ml-py wheel, checked before anything is uploaded."""
    root = root or REPO
    req, wheels, out = tmp / "nvml-requirements.txt", tmp / "nvml", tmp / "deb"
    req.write_text(nvml_requirement((root / "requirements.txt").read_text()))
    wheels.mkdir()
    out.mkdir()
    run(py, "-m", "pip", "download", "--quiet", "--no-deps", "--require-hashes",
        "--only-binary", ":all:", "--dest", wheels, "-r", req)
    found = sorted(wheels.glob("nvidia_ml_py-*.whl"))
    if len(found) != 1:
        raise ReleaseError(f"expected one nvidia-ml-py wheel, got {found}")
    try:
        deb = debpkg.build_deb(wheel, found[0], version,
                               (root / "LICENSE").read_text(encoding="utf-8"), out,
                               mtime=int(os.environ.get("SOURCE_DATE_EPOCH") or time.time()))
        debpkg.check_deb(deb, version)
    except debpkg.DebError as e:
        raise ReleaseError(f"Debian package: {e}")
    if shutil.which("dpkg-deb"):
        run("dpkg-deb", "--info", deb)
    return deb


def deb_note(deb, sha256):
    return (f"\n\n### Debian package\n\nFor DGX OS, Ubuntu and Debian, no pip needed:\n\n"
            f"```bash\nsudo apt install ./{deb.name}\n```\n\n"
            f"SHA-256 `{sha256}`")


def dashboard_note(path):
    return (f"\n\n### Grafana dashboard\n\n`{path.name}` shows the Prometheus metrics. "
            "In Grafana: Dashboards, New, Import, upload the file, pick the Prometheus "
            "data source. Steps: README, \"Prometheus and Grafana\".")


def release(version, dry_run, deb_out=None):
    notes = check_source(REPO, version)
    dashboard = check_dashboard(REPO)
    pypi_token = github_token = None
    if not dry_run:
        pypi_token = read_token("PYPI_TOKEN_FILE")
        github_token = read_token("GITHUB_TOKEN_FILE")
    if pypi_files(version) is not None:
        if not dry_run:
            raise ReleaseError(f"{PROJECT} {version} is already on PyPI")
        print(f"note: {version} is already on PyPI; a real run would stop here")

    with tempfile.TemporaryDirectory(prefix="spark-smi-release-") as tmp:
        tmp = Path(tmp)
        src, dist, venv = tmp / "src", tmp / "dist", tmp / "venv"
        # A clean copy, so a leftover build/ can never reach the package.
        shutil.copytree(REPO, src, ignore=shutil.ignore_patterns(
            ".git", "scratchpad", "build", "dist", "*.egg-info", "__pycache__"))

        run(sys.executable, "-m", "venv", venv)
        py = venv / "bin" / "python"
        run(py, "-m", "pip", "install", "--quiet", "--require-hashes",
            "--only-binary", ":all:", "-r", LOCK)
        run(py, "-m", "build", "--no-isolation", "--outdir", dist, src)
        files = check_dist(dist, version)
        check_metadata(files, version)
        deb = build_package(py, tmp, files[0], version)
        deb_sha = hashlib.sha256(deb.read_bytes()).hexdigest()
        # The apt repository's three files (#41), signed and checked before
        # anything is published. A dry run has no signer, so it checks the index.
        apt_files = []
        try:
            if dry_run:
                aptrepo.release_file(aptrepo.packages(deb), version)
            elif aptrepo.enabled():
                apt_files = aptrepo.build(deb, version, tmp, aptrepo.signer())
        except aptrepo.AptError as e:
            raise ReleaseError(f"apt repository: {e}")
        if dry_run:
            if deb_out:
                shutil.copy2(deb, Path(deb_out) / deb.name)
            print(f"dry run ok: {', '.join(p.name for p in files)}, "
                  f"{deb.name} (sha256 {deb_sha}), {dashboard.name}")
            return

        for path in files:
            pypi_upload(pypi_token, path)
        # The upload cannot be undone, so the release page comes next, whatever
        # the checks below find. A bad check still fails the run and alerts.
        page = github_release(github_token, version,
                              notes + deb_note(deb, deb_sha) + dashboard_note(dashboard))
        print("released:", page["html_url"], flush=True)
        problems = []
        try:
            asset = upload_asset(github_token, page, deb)
            verify_asset(asset, deb_sha, deb.stat().st_size)
            print(f"attached {deb.name}", flush=True)
        except ReleaseError as e:
            problems.append(str(e))
        try:
            data = dashboard.read_bytes()
            asset = upload_asset(github_token, page, dashboard, "application/json")
            verify_asset(asset, hashlib.sha256(data).hexdigest(), len(data), dashboard.name)
            print(f"attached {dashboard.name}", flush=True)
        except ReleaseError as e:
            problems.append(str(e))
        for path in apt_files:
            try:
                data = path.read_bytes()
                asset = upload_asset(github_token, page, path, "text/plain")
                verify_asset(asset, hashlib.sha256(data).hexdigest(), len(data), path.name)
                print(f"attached {path.name}", flush=True)
            except ReleaseError as e:
                problems.append(str(e))
        if problems:
            # Not Latest: apt and the download links stay on the last good one.
            print("not marked Latest: a file is missing", flush=True)
        else:
            try:
                make_latest(github_token, page)
                print("marked Latest", flush=True)
            except ReleaseError as e:
                problems.append(str(e))
        verify_pypi(files, version)
        print(f"PyPI holds the built files for {PROJECT} {version}")
        if problems:
            raise ReleaseError("; ".join(problems))


def main():
    ap = argparse.ArgumentParser(description="Publish a spark-smi release.")
    ap.add_argument("version", help="X.Y.Z, without the leading v")
    ap.add_argument("--dry-run", action="store_true",
                    help="stop before the upload; needs no tokens")
    ap.add_argument("--deb-out", metavar="DIR",
                    help="with --dry-run: copy the built .deb into DIR")
    args = ap.parse_args()
    try:
        release(args.version, args.dry_run, args.deb_out)
    except (ReleaseError, subprocess.CalledProcessError) as e:
        print(f"release failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

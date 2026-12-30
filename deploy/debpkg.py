#!/usr/bin/env python3
"""Build spark-smi's Debian package from the release's own wheel.

    spark-smi_X.Y.Z_all.deb   installs with `sudo apt install ./<file>`

DGX OS / Ubuntu 24.04 refuses `pip install` into the system Python (PEP
668). This package needs no pip at all: the code goes to /usr/lib/spark-smi,
the `spark-smi` command to /usr/bin, and psutil comes from the system's own
python3-psutil. nvidia-ml-py (one pure-Python file, pynvml.py, BSD) ships
inside, from the hash-pinned wheel in requirements.txt, so the package
runs the same NVML binding version as a pip install.

It also installs the agent's systemd unit (spark_smi/spark-smi.service, #27),
not enabled: an upgrade restarts a running agent onto the new code, and
removing the package stops it.

Standard library only (ar, tar and gzip written here), so the release
runner needs no dpkg. The code is taken from the very wheel uploaded to
PyPI, so both carry the same bytes.
"""
import gzip
import hashlib
import io
import re
import tarfile
import zipfile
from pathlib import Path

PACKAGE = "spark-smi"
LIBDIR = "usr/lib/spark-smi"
UNIT = "usr/lib/systemd/system/spark-smi.service"
UNIT_SOURCE = Path(__file__).resolve().parent.parent / "spark_smi" / "spark-smi.service"
HOMEPAGE = "https://github.com/chappa-ai-llc/spark-smi"
MAINTAINER = "chappa-ai-llc <support@chappa.ai>"
# Floors from pyproject.toml (requires-python) and requirements.in (psutil).
DEPENDS = "python3 (>= 3.8), python3-psutil (>= 5.9.0)"

LAUNCHER = """#!/usr/bin/python3 -I
# spark-smi, installed from the Debian package: the code is in
# /usr/lib/spark-smi, psutil is the system's python3-psutil.
import sys
sys.path.insert(0, "/usr/lib/spark-smi")
from spark_smi.app import main
sys.exit(main())
"""

# The unit is never enabled or started here; the owner turns it on. These
# do what dh_installsystemd's snippets do for a unit left disabled.
POSTINST = """#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    python3 -m compileall -q /usr/lib/spark-smi >/dev/null 2>&1 || true
    if [ -d /run/systemd/system ]; then
        systemctl daemon-reload >/dev/null 2>&1 || true
        # an upgrade moves a running agent onto the new code
        if [ -n "$2" ]; then
            systemctl try-restart spark-smi.service >/dev/null 2>&1 || true
        fi
    fi
    if grep -qs "^# Written by spark-smi --setup-agent" /etc/systemd/system/spark-smi.service; then
        echo "spark-smi: the agent still runs its own copy; run spark-smi --setup-agent once to use this package."
    fi
fi
"""

PRERM = """#!/bin/sh
set -e
if [ "$1" = "remove" ] && [ -d /run/systemd/system ]; then
    systemctl stop spark-smi.service >/dev/null 2>&1 || true
fi
rm -rf /usr/lib/spark-smi/__pycache__ /usr/lib/spark-smi/spark_smi/__pycache__
"""

# remove keeps an enabled unit's link (a reinstall runs it again); purge
# drops it. /etc/spark-smi holds the owner's token and is left alone.
POSTRM = """#!/bin/sh
set -e
if [ "$1" = "purge" ]; then
    rm -f /etc/systemd/system/multi-user.target.wants/spark-smi.service
fi
if [ -d /run/systemd/system ]; then
    systemctl daemon-reload >/dev/null 2>&1 || true
fi
"""

DESCRIPTION = """\
Terminal system monitor for NVIDIA DGX Spark and other GPU hosts
 SPARK-SMI is a curses dashboard for NVIDIA Grace Blackwell (GB10) and
 other Linux GPU hosts: CPU clusters, unified memory, GPUs, NICs with
 RDMA counters, disks, thermals and power rails, found at run time.
 Cluster pages show several nodes side by side.
 .
 Run `spark-smi -l` for the live view, `spark-smi --help` for the rest."""


class DebError(Exception):
    pass


def deb_name(version):
    return f"{PACKAGE}_{version}_all.deb"


def _wheel_members(wheel, prefix):
    """{relative path: bytes} for every file under `prefix/` in a wheel."""
    out = {}
    with zipfile.ZipFile(wheel) as z:
        for name in z.namelist():
            if name.startswith(prefix + "/") and not name.endswith("/") \
                    and "__pycache__" not in name:
                out[name] = z.read(name)
    if not out:
        raise DebError(f"{Path(wheel).name} has no {prefix}/")
    return out


def _pynvml(wheel):
    with zipfile.ZipFile(wheel) as z:
        if "pynvml.py" not in z.namelist():
            raise DebError(f"{Path(wheel).name} has no pynvml.py")
        meta = next(n for n in z.namelist() if n.endswith(".dist-info/METADATA"))
        version = re.search(r"^Version: (\S+)$", z.read(meta).decode(), re.M).group(1)
        return z.read("pynvml.py"), version


def _copyright(license_text, nvml_version):
    return (
        "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"
        f"Upstream-Name: spark-smi\nSource: {HOMEPAGE}\n\n"
        "Files: *\nCopyright: chappa-ai-llc\nLicense: MIT\n"
        + "".join(f" {line}\n" if line.strip() else " .\n"
                  for line in license_text.strip().splitlines())
        + f"\nFiles: usr/lib/spark-smi/pynvml.py\n"
        f"Comment: nvidia-ml-py {nvml_version}, vendored unchanged.\n"
        "Copyright: NVIDIA Corporation\n"
        "License: BSD-3-Clause\n"
        " The full license text is the comment at the top of\n"
        " /usr/lib/spark-smi/pynvml.py.\n")


def _tar(entries, mtime):
    """gzip'd tar of [(path, bytes or None for a dir, mode)], root-owned."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as t:
        for path, data, mode in entries:
            info = tarfile.TarInfo("./" + path if path else ".")
            info.mtime, info.mode = mtime, mode
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            if data is None:
                info.type = tarfile.DIRTYPE
                t.addfile(info)
            else:
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=mtime) as g:
        g.write(raw.getvalue())
    return out.getvalue()


def _ar(members, mtime):
    """A Debian `ar` archive: [(name, bytes)] in order."""
    out = [b"!<arch>\n"]
    for name, data in members:
        head = (f"{name:<16}{mtime:<12}{0:<6}{0:<6}{'100644':<8}"
                f"{len(data):<10}`\n").encode("ascii")
        if len(head) != 60:
            raise DebError(f"ar header for {name} is {len(head)} bytes")
        out += [head, data, b"\n" if len(data) % 2 else b""]
    return b"".join(out)


def build_deb(wheel, nvml_wheel, version, license_text, out_dir, mtime=0):
    """Write deb_name(version) into out_dir and return its path."""
    files = {f"{LIBDIR}/{k}": v for k, v in
             _wheel_members(wheel, "spark_smi").items()}
    init = files.get(f"{LIBDIR}/spark_smi/__init__.py", b"").decode()
    if f'VERSION = "{version}"' not in init:
        raise DebError(f"the wheel's spark_smi/__init__.py is not {version}")
    nvml, nvml_version = _pynvml(nvml_wheel)
    files[f"{LIBDIR}/pynvml.py"] = nvml
    files["usr/share/doc/spark-smi/copyright"] = \
        _copyright(license_text, nvml_version).encode()
    files["usr/bin/spark-smi"] = LAUNCHER.encode()
    files[UNIT] = UNIT_SOURCE.read_bytes()

    dirs = set()
    for path in files:
        parts = path.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:i]))
    entries = [("", None, 0o755)] + [(d, None, 0o755) for d in sorted(dirs)]
    entries += [(p, files[p], 0o755 if p == "usr/bin/spark-smi" else 0o644)
                for p in sorted(files)]

    size_kib = (sum(len(v) for v in files.values()) + 1023) // 1024
    control = (f"Package: {PACKAGE}\nVersion: {version}\nArchitecture: all\n"
               f"Maintainer: {MAINTAINER}\nInstalled-Size: {size_kib}\n"
               f"Depends: {DEPENDS}\nSection: utils\nPriority: optional\n"
               f"Homepage: {HOMEPAGE}\nDescription: {DESCRIPTION}\n")
    md5sums = "".join(f"{hashlib.md5(files[p]).hexdigest()}  {p}\n"
                      for p in sorted(files))
    control_tar = _tar([("", None, 0o755),
                        ("control", control.encode(), 0o644),
                        ("md5sums", md5sums.encode(), 0o644),
                        ("postinst", POSTINST.encode(), 0o755),
                        ("prerm", PRERM.encode(), 0o755),
                        ("postrm", POSTRM.encode(), 0o755)], mtime)
    data_tar = _tar(entries, mtime)

    out = Path(out_dir) / deb_name(version)
    out.write_bytes(_ar([("debian-binary", b"2.0\n"),
                         ("control.tar.gz", control_tar),
                         ("data.tar.gz", data_tar)], mtime))
    return out


def read_deb(path):
    """{'control': str, 'files': {path: (mode, bytes)}, 'scripts': {...}}:
    the reader the tests and the release check use (no dpkg needed)."""
    blob = Path(path).read_bytes()
    if not blob.startswith(b"!<arch>\n"):
        raise DebError("not an ar archive")
    pos, members = 8, []
    while pos < len(blob):
        head = blob[pos:pos + 60]
        name, size = head[:16].decode().strip(), int(head[48:58])
        members.append((name, blob[pos + 60:pos + 60 + size]))
        pos += 60 + size + (size % 2)
    names = [m[0] for m in members]
    if names != ["debian-binary", "control.tar.gz", "data.tar.gz"]:
        raise DebError(f"unexpected members {names}")
    if members[0][1] != b"2.0\n":
        raise DebError("debian-binary is not 2.0")

    def untar(data):
        out = {}
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
            for m in t.getmembers():
                if m.isfile():
                    out[m.name[2:]] = (m.mode, t.extractfile(m).read(), m.uid, m.gid)
        return out

    ctl, data = untar(members[1][1]), untar(members[2][1])
    return {"control": ctl["control"][1].decode(),
            "md5sums": ctl["md5sums"][1].decode(),
            "scripts": {k: v for k, v in ctl.items() if k in ("postinst", "prerm", "postrm")},
            "files": data}


def check_deb(path, version):
    """Stop the release if the package is not what it should be."""
    deb = read_deb(path)
    fields = dict(re.findall(r"^([A-Za-z-]+): (.*)$", deb["control"], re.M))
    if fields.get("Package") != PACKAGE or fields.get("Version") != version \
            or fields.get("Architecture") != "all":
        raise DebError(f"control names {fields.get('Package')} "
                       f"{fields.get('Version')} {fields.get('Architecture')}")
    files = deb["files"]
    for need in ("usr/bin/spark-smi", f"{LIBDIR}/pynvml.py",
                 f"{LIBDIR}/spark_smi/app.py", "usr/share/doc/spark-smi/copyright", UNIT):
        if need not in files:
            raise DebError(f"the package has no {need}")
    if files["usr/bin/spark-smi"][0] != 0o755:
        raise DebError("usr/bin/spark-smi is not executable")
    unit = files[UNIT][1].decode()
    if "ExecStart=/usr/bin/spark-smi --serve" not in unit \
            or "LoadCredential=token:/etc/spark-smi/token" not in unit:
        raise DebError(f"{UNIT} does not run the agent with its token")
    if any(uid or gid for _, _, uid, gid in files.values()):
        raise DebError("a file is not owned by root")
    for line in deb["md5sums"].splitlines():
        digest, name = line.split("  ", 1)
        if hashlib.md5(files[name][1]).hexdigest() != digest:
            raise DebError(f"md5sums disagrees for {name}")
    return deb

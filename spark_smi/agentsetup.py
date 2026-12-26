"""--setup-agent / --remove-agent: turn this node's agent on or off (#30).

One command for what the README's "Run the agent as a service" does by hand,
from a pip, pipx or venv install as well as the Debian package:

    token  ->  /etc/spark-smi/token (root only)
    code   ->  /usr/local/lib/spark-smi (root-owned; not with the package)
    unit   ->  /etc/systemd/system/spark-smi.service (not with the package)

It runs as the user and calls sudo for each step that needs root, so the
user's own install and home stay theirs. The sandboxed service cannot read
a home directory, and root should not run code a user can rewrite, which is
why a pip install's code is copied. The unit is the one the package ships
(spark-smi.service beside this file) with its ExecStart changed. A unit
somebody wrote by hand (no MARKER) is never touched.

The token goes to root through a pipe: never printed, never an argument.
Standard library only."""
import getpass
import importlib.util
import io
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import time

from . import VERSION, cluster, node

PYTHON = "/usr/bin/python3"
LIB_PARENT = "/usr/local/lib"
LIBDIR = LIB_PARENT + "/spark-smi"
UNIT_ETC = "/etc/systemd/system/spark-smi.service"
UNIT_PACKAGED = ("/usr/lib/systemd/system/spark-smi.service",
                 "/lib/systemd/system/spark-smi.service")
PACKAGED_INIT = "/usr/lib/spark-smi/spark_smi/__init__.py"
DROPIN_DIR = "/etc/systemd/system/spark-smi.service.d"
AGENT_TOKEN = "/etc/spark-smi/token"
MARKER = "# Written by spark-smi --setup-agent"
EXEC_PACKAGED = "ExecStart=/usr/bin/spark-smi --serve"
EXEC_COPY = f"ExecStart={LIBDIR}/spark-smi --serve"

LAUNCHER = f"""#!{PYTHON} -I
# The agent's own copy of spark-smi, made by spark-smi --setup-agent.
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from spark_smi.app import main
sys.exit(main())
"""

# Root's shell steps are fixed text; data reaches them on standard input.
WRITE_TOKEN = ("umask 077; mkdir -p /etc/spark-smi && chmod 700 /etc/spark-smi && "
               "cat > /etc/spark-smi/token.new && mv -f /etc/spark-smi/token.new /etc/spark-smi/token")
UNPACK = f"mkdir -p {LIB_PARENT} && rm -rf {LIBDIR}.new && tar -xf - -C {LIB_PARENT}"
SWAP = (f"rm -rf {LIBDIR}.old; if [ -e {LIBDIR} ]; then mv {LIBDIR} {LIBDIR}.old; fi; "
        f"mv {LIBDIR}.new {LIBDIR} && rm -rf {LIBDIR}.old")
WRITE_UNIT = f"umask 022; cat > {UNIT_ETC}.new && mv -f {UNIT_ETC}.new {UNIT_ETC}"


class SetupError(Exception):
    """A reason to stop, worded for the person running the command."""


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


def root_run(argv, data=None, capture=False, check=True):
    """Run argv as root (through sudo unless already root). `data` is its
    standard input; sudo asks for the password on the terminal itself."""
    if os.geteuid() != 0:
        argv = ["sudo"] + argv
    kw = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
    p = subprocess.run(argv, stdout=subprocess.PIPE if capture else None, **kw)
    if check and p.returncode:
        raise SetupError(f"this step failed: {argv[-1] if len(argv) < 5 else ' '.join(argv)}")
    return p


def unit_kind():
    """"hand" (someone's own unit, or a masked one), "package" (the .deb's)
    or "copy" (nothing yet, or this command's own)."""
    if os.path.lexists(UNIT_ETC) and MARKER not in (_read(UNIT_ETC) or ""):
        return "hand"
    return "package" if any(os.path.exists(p) for p in UNIT_PACKAGED) else "copy"


def unit_text():
    """The packaged unit, run from LIBDIR and marked as ours."""
    text = _read(os.path.join(os.path.dirname(os.path.abspath(__file__)), "spark-smi.service"))
    if not text or EXEC_PACKAGED not in text or "[Unit]" not in text:
        raise SetupError("this install has no spark-smi.service file; reinstall spark-smi")
    body = text[text.index("[Unit]"):].replace(EXEC_PACKAGED, EXEC_COPY)
    return f"{MARKER} (run it again after an upgrade; remove with --remove-agent).\n{body}"


def code_tar():
    """A tar of spark-smi.new/: the launcher, this package, psutil and
    pynvml, all owned by root, whoever's install they come from."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as t:
        def put(name, data, mode=0o644):
            info = tarfile.TarInfo("spark-smi.new" + ("/" + name if name else ""))
            info.mode, info.mtime = mode, int(time.time())
            info.uname = info.gname = "root"
            if data is None:
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                t.addfile(info)
            else:
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))

        def put_file(name, path):
            with open(path, "rb") as f:
                put(name, f.read())

        put("", None)
        put("spark-smi", LAUNCHER.encode(), 0o755)
        for mod in ("spark_smi", "psutil", "pynvml"):
            spec = importlib.util.find_spec(mod)
            if spec is None or not spec.origin:
                if mod == "pynvml":
                    continue   # the collectors fall back to nvidia-smi
                raise SetupError(f"cannot find the Python package {mod}")
            if not spec.submodule_search_locations:
                put_file(os.path.basename(spec.origin), spec.origin)
                continue
            top = os.path.dirname(spec.origin)
            for folder, dirs, files in os.walk(top):
                dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", "tests"))
                rel = os.path.relpath(folder, os.path.dirname(top))
                put(rel, None)
                for name in sorted(files):
                    put_file(f"{rel}/{name}", os.path.join(folder, name))
    return raw.getvalue()


def clean_token(text, where):
    """A token fit for an HTTP header: one printable word."""
    token = (text or "").strip()
    if not token:
        raise SetupError(f"{where} holds no token")
    if not re.fullmatch(r"[\x21-\x7e]+", token):
        raise SetupError(f"{where} is not a token (one line, no spaces)")
    return token


def fetch_token(host):
    """The viewer's token from another node, over the user's own ssh."""
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@:-]*", host or ""):
        raise SetupError("--token-from: give a host name ssh can reach, such as node-1")
    try:
        p = subprocess.run(["ssh", "-o", "ConnectTimeout=10", "--", host,
                            "cat .config/spark-smi/token"], stdout=subprocess.PIPE)
    except OSError as e:
        raise SetupError(f"cannot run ssh: {e.strerror}")
    if p.returncode:
        raise SetupError(f"could not read ~/.config/spark-smi/token on {host}. If ssh worked, run "
                         f"spark-smi --setup-agent on {host} first, then this again")
    return clean_token(p.stdout.decode("utf-8", "replace"), f"~/.config/spark-smi/token on {host}")


def choose_token(copied, interactive):
    """(token to install or None to keep the agent's, the token, a line that
    says where it came from)."""
    have = root_run(["test", "-s", AGENT_TOKEN], check=False).returncode == 0
    if copied:
        return copied, copied, "copied from the other node"
    if have:
        text = root_run(["cat", AGENT_TOKEN], capture=True).stdout.decode("utf-8", "replace")
        return None, clean_token(text, AGENT_TOKEN), "kept the one this agent already has"
    try:
        mine, _ = cluster.read_token(default=cluster.default_token_file())
    except cluster.TokenError as e:
        raise SetupError(str(e))
    if mine:
        mine = clean_token(mine, "your token")
        return mine, mine, "the one you already use for --cluster"
    if interactive:
        typed = getpass.getpass("Paste the token your other nodes use (it stays hidden), "
                                "or press Enter to make a new one: ")
        if typed.strip():
            typed = clean_token(typed, "what you pasted")
            return typed, typed, "the one you pasted"
    new = secrets.token_urlsafe(32)
    return new, new, "a new one"


def save_viewer_token(token, replace):
    """Keep the token where --cluster looks for it. Returns a line to print,
    or None when it is there already."""
    path = cluster.default_token_file()
    old = _read(path)
    if old is not None and old.strip() == token:
        return None
    if os.path.lexists(path) and not replace:
        return f"Note: {path} holds a different token, so --cluster may be refused. It was left as it is."
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".new"
    if os.path.lexists(tmp):
        os.unlink(tmp)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(token + "\n")
    os.replace(tmp, path)
    return f"Saved the token for --cluster in {path}."


def _active():
    p = subprocess.run(["systemctl", "is-active", "spark-smi"], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL)
    return p.stdout.decode().strip() == "active"


def _port_open():
    try:
        socket.create_connection(("127.0.0.1", cluster.DEFAULT_PORT), timeout=2).close()
        return True
    except OSError:
        return False


def _dropins():
    try:
        return any(n.endswith(".conf") for n in os.listdir(DROPIN_DIR))
    except OSError:
        return False


def wait_answer(seconds=20):
    """True once the service is up and its port has answered twice, a
    second apart (a crash loop never does)."""
    good, end = 0, time.monotonic() + seconds
    while time.monotonic() < end:
        good = good + 1 if _active() and _port_open() else 0
        if good >= 2:
            return True
        time.sleep(1)
    return False


def _preflight():
    if not sys.platform.startswith("linux") or not os.path.isdir("/run/systemd/system"):
        raise SetupError("this needs Linux with systemd. Run spark-smi --serve another way here")
    if os.geteuid() == 0 and os.environ.get("SUDO_USER"):
        raise SetupError("run it without sudo; it asks for your password itself")
    if os.geteuid() != 0 and not shutil.which("sudo"):
        raise SetupError("sudo is not installed; run this as root")


def _agree(question, yes):
    if yes:
        return
    if not sys.stdin.isatty():
        raise SetupError("there is no terminal to ask on; add --yes to go ahead")
    if input(f"{question} [y/N] ").strip().lower() not in ("y", "yes"):
        raise SetupError("nothing was changed")


def setup(token_from=None, yes=False):
    _preflight()
    kind = unit_kind()
    if kind == "hand":
        raise SetupError(f"{UNIT_ETC} was written by hand (or is masked), so it was left alone. "
                         "To use this command, delete that file first")
    if kind == "copy" and not os.path.exists(PYTHON):
        raise SetupError(f"the agent runs on {PYTHON}, which is missing")
    dropins = _dropins()
    if not dropins and not _active() and _port_open():
        raise SetupError(f"something already listens on port {cluster.DEFAULT_PORT}, perhaps an agent "
                         "you started by hand. Stop it, then run this again")
    unit = unit_text() if kind == "copy" else None
    print(f"This sets up the spark-smi agent on {node.hostname()}:")
    print(f"  - the shared token in {AGENT_TOKEN}, readable by root only")
    if kind == "copy":
        print(f"  - spark-smi {VERSION} in {LIBDIR}, for the service to run")
        print(f"  - the service in {UNIT_ETC}")
    else:
        print("  - the service from the spark-smi Debian package")
    print(f"  - the service started now and at every boot, on TCP port {cluster.DEFAULT_PORT}")
    print("It uses sudo, which may ask for your password.")
    _agree("Go ahead?", yes)

    copied = fetch_token(token_from) if token_from is not None else None
    new, token, source = choose_token(copied, sys.stdin.isatty() and not yes)
    if kind == "copy":
        root_run(["sh", "-c", UNPACK], data=code_tar())
        # Prove the copy runs on the system Python before it replaces a
        # working one.
        try:
            p = subprocess.run([f"{LIBDIR}.new/spark-smi", "--version"], stdout=subprocess.PIPE)
            ok = p.returncode == 0 and VERSION in p.stdout.decode()
        except OSError:
            ok = False
        if not ok:
            root_run(["rm", "-rf", f"{LIBDIR}.new"], check=False)
            raise SetupError(f"spark-smi's copy does not run on {PYTHON}; the Debian package will")
    if new:
        root_run(["sh", "-c", WRITE_TOKEN], data=(new + "\n").encode())
    print(f"Token: {source}.")
    if kind == "copy":
        root_run(["sh", "-c", SWAP])
        root_run(["sh", "-c", WRITE_UNIT], data=unit.encode())
    elif os.path.exists(UNIT_ETC):
        # ours, from before the package was installed: it hides the package's
        root_run(["rm", "-rf", UNIT_ETC, LIBDIR])
    root_run(["systemctl", "daemon-reload"])
    root_run(["systemctl", "enable", "spark-smi"])
    root_run(["systemctl", "restart", "spark-smi"])
    note = save_viewer_token(token, replace=copied is not None)
    if note:
        print(note)
    if wait_answer():
        print(f"The agent is running and answers on port {cluster.DEFAULT_PORT}.")
    elif _active() and dropins:
        print(f"The agent is running. It does not answer on port {cluster.DEFAULT_PORT}; "
              f"a file in {DROPIN_DIR} may set another port.")
    else:
        print("The agent did not start. Its last messages:", file=sys.stderr)
        root_run(["journalctl", "-u", "spark-smi", "-n", "15", "--no-pager"], check=False)
        return 1

    if kind == "copy":
        print("After you upgrade spark-smi, run this again to update the agent.")
    else:
        m = re.search(r'VERSION = "([^"]+)"', _read(PACKAGED_INIT) or "")
        if m and m.group(1) != VERSION:
            print(f"The agent runs the Debian package's spark-smi {m.group(1)}; this command is {VERSION}. "
                  "Install the matching .deb to update the agent.")
    if not dropins:
        print("The token and samples cross the network in clear text until you add TLS "
              "(README, \"Run the agent as a service\").")
    me = node.hostname()
    print(f"\nOn each other node:  spark-smi --setup-agent --token-from {me}")
    print(f"Then watch them all: spark-smi -l --page 3 --cluster {me},<other node>")
    return 0


def remove(yes=False):
    _preflight()
    kind = unit_kind()
    if kind == "hand":
        raise SetupError(f"{UNIT_ETC} was written by hand (or is masked), so it was left alone")
    ours = os.path.exists(UNIT_ETC)
    if not ours and kind != "package":
        print("There is no agent service here.")
        return 0
    print(f"This stops the spark-smi agent on {node.hostname()} and keeps it off at boot.")
    _agree("Go ahead?", yes)
    root_run(["systemctl", "disable", "--now", "spark-smi"])
    if ours:
        root_run(["rm", "-rf", UNIT_ETC, LIBDIR])
        root_run(["systemctl", "daemon-reload"])
    print(f"The agent is off. Its token stays in {AGENT_TOKEN}.")
    return 0


def run(action, token_from=None, yes=False):
    """app.main()'s entry: the exit status, every refusal one plain line."""
    try:
        return remove(yes) if action == "remove" else setup(token_from, yes)
    except SetupError as e:
        print(f"--{action}-agent: {e}.", file=sys.stderr)
    except (KeyboardInterrupt, EOFError):
        print("\nstopped.", file=sys.stderr)
    return 1

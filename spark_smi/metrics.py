"""Prometheus text exposition of one sample (--serve's GET /metrics, and
--metrics for node_exporter's textfile collector), and the same series as
CSV columns (flat(), --csv).

render(payload) takes the same wire payload --json and /sample produce
(cluster.build_json_payload: plain dicts, mem.vm/mem.swap as dicts) and
returns text in the Prometheus exposition format 0.0.4. Every series is a
gauge: the collectors already turn counters into rates, so the rates are
what is exported. Base units throughout (bytes, hertz, watts, celsius,
ratios 0-1), per the Prometheus naming guide.

Same rule as the screen: no sensor, no series. A value that is missing or
not a number is left out rather than exported as 0. Process names and
command lines are never exported, whatever --share-tasks says.
Stdlib only.
"""
import math

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
PREFIX = "spark_smi_"


def _num(v):
    """A finite float, or None."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _watts(text):
    """'34 W' -> 34.0; None for 'N/A' or anything else."""
    try:
        return _num(str(text).split()[0])
    except Exception:
        return None


def _percent_ratio(v):
    f = _num(v)
    return None if f is None else f / 100.0


def _fan_ratio(text):
    s = str(text or "").strip()
    return _percent_ratio(s[:-1]) if s.endswith("%") else None


def escape(value):
    """A label value as the exposition format wants it: backslash, double
    quote and newline escaped."""
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _fmt(v):
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return repr(round(v, 9))   # 0.202, not 0.20199999999999999


class _Families:
    """Collects samples per metric family, in first-seen order, and drops a
    repeated label set (the format forbids duplicate series)."""

    def __init__(self):
        self.order = []
        self.fams = {}

    def add(self, metric, help_text, value, /, **labels):
        # positional-only, so a label may be called "name"
        v = _num(value)
        if v is None:
            return
        name = PREFIX + metric
        fam = self.fams.get(name)
        if fam is None:
            fam = self.fams[name] = {"help": help_text, "samples": {}}
            self.order.append(name)
        key = tuple(sorted(labels.items()))
        if key not in fam["samples"]:
            fam["samples"][key] = v

    def flat(self):
        """{column: value} for CSV (#22): the family without the prefix,
        then its identifying labels in brackets; descriptive labels
        (DESCRIPTIVE) are left out of the name. The info family has no
        place in a row of numbers."""
        out = {}
        for name in self.order:
            short = name[len(PREFIX):]
            if short == "info":
                continue
            for key, v in self.fams[name]["samples"].items():
                ids = [f"{k}={val}" for k, val in key if k not in DESCRIPTIVE]
                out.setdefault(f"{short}[{','.join(ids)}]" if ids else short, v)
        return out

    def text(self):
        lines = []
        for name in self.order:
            fam = self.fams[name]
            lines.append(f"# HELP {name} {fam['help']}")
            lines.append(f"# TYPE {name} gauge")
            for key, v in fam["samples"].items():
                lab = ",".join(f'{k}="{escape(val)}"' for k, val in key)
                lines.append(f"{name}{{{lab}}} {_fmt(v)}" if lab else f"{name} {_fmt(v)}")
        return "\n".join(lines) + "\n"


DESCRIPTIVE = ("name", "hardware", "model")   # labels that describe, not identify


def render(payload):
    """The payload as Prometheus text. Never raises on a malformed section:
    that section is left out."""
    return _collect(payload).text()


def flat(payload):
    """The payload's series as {CSV column: value} (#22)."""
    return _collect(payload).flat()


def csv_value(v):
    """A cell: the same number format as the exposition text, '' for none."""
    return "" if v is None else _fmt(v)


def _collect(payload):
    f = _Families()
    p = payload or {}
    f.add("info", "Agent identity; the value is always 1.", 1,
          node=p.get("node") or "", version=p.get("version") or "", model=p.get("model") or "")
    for section in (_cpu, _memory, _gpus, _network, _disks, _thermal, _power):
        try:
            section(f, p)
        except Exception:
            pass
    return f


def _cpu(f, p):
    cpu = p.get("cpu") or {}
    for cl in cpu.get("clusters") or []:
        name = cl.get("label") or "CPU"
        f.add("cpu_cluster_utilization_ratio", "Average load of one CPU core type, 0-1.",
              _percent_ratio(cl.get("avg")), cluster=name)
        ghz = _num(cl.get("ghz"))
        f.add("cpu_cluster_frequency_hertz", "Current clock of one CPU core type.",
              None if ghz is None else ghz * 1e9, cluster=name)
    for i, load in enumerate(cpu.get("percpu") or []):
        f.add("cpu_core_utilization_ratio", "Load of one logical CPU, 0-1.", _percent_ratio(load), core=str(i))
    f.add("cpu_temperature_celsius", "CPU package temperature.", cpu.get("temp"))
    for period, v in zip(("1m", "5m", "15m"), cpu.get("loadavg") or []):
        f.add("load_average", "System load average.", v, period=period)


def _memory(f, p):
    mem = p.get("mem") or {}
    vm = mem.get("vm") or {}
    total, avail = _num(vm.get("total")), _num(vm.get("available"))
    f.add("memory_total_bytes", "Physical memory.", total)
    f.add("memory_available_bytes", "Memory available to new work.", avail)
    if total is not None and avail is not None:
        f.add("memory_used_bytes", "Memory in use: total minus available.", total - avail)
    f.add("memory_cached_bytes", "Page cache.", vm.get("cached"))
    swap = mem.get("swap") or {}
    f.add("swap_total_bytes", "Swap space.", swap.get("total"))
    f.add("swap_used_bytes", "Swap in use.", swap.get("used"))
    f.add("memory_gpu_allocated_bytes", "Unified memory the GPU driver has allocated.", mem.get("gpu_alloc"))


def _gpus(f, p):
    caps = ((p.get("caps") or {}).get("gpu")) or []
    for i, g in enumerate(p.get("gpus") or []):
        c = caps[i] if i < len(caps) else {}
        lab = {"gpu": str(g.get("id", i)), "name": str(g.get("name") or "GPU")}
        f.add("gpu_utilization_ratio", "GPU load, 0-1.", _percent_ratio(g.get("util")), **lab)
        f.add("gpu_temperature_celsius", "GPU core temperature.", g.get("temp"), **lab)
        if c.get("power_draw", True):
            f.add("gpu_power_watts", "GPU power draw.", _watts(g.get("pwr_str")), **lab)
        if c.get("power_limit"):
            mw = _num(g.get("power_limit_mw"))
            f.add("gpu_power_limit_watts", "GPU power limit.", None if mw is None else mw / 1000, **lab)
        if c.get("mem_local", True):
            f.add("gpu_memory_used_bytes", "GPU memory in use (discrete GPUs).", g.get("mem_used"), **lab)
            f.add("gpu_memory_total_bytes", "GPU memory (discrete GPUs).", g.get("mem_total"), **lab)
        for key, name in (("clk_sm", "sm"), ("clk_mem", "memory"), ("clk_video", "video")):
            mhz = _num(g.get(key))
            f.add("gpu_clock_hertz", "GPU clock.", None if mhz is None else mhz * 1e6, clock=name, **lab)
        if c.get("fan"):
            f.add("gpu_fan_ratio", "GPU fan speed, 0-1.", _fan_ratio(g.get("fan")), **lab)
        for key, name in (("pcie_rx_kbs", "receive"), ("pcie_tx_kbs", "transmit")):
            kbs = _num(g.get(key))
            f.add("gpu_pcie_bytes_per_second", "GPU PCIe throughput.",
                  None if kbs is None else kbs * 1000, direction=name, **lab)
        flags = (g.get("throttle") or {}).get("flags") or {}
        for reason, on in flags.items():
            f.add("gpu_throttled", "1 while the GPU is held back for this reason.", 1 if on else 0,
                  reason=reason, **lab)


def _network(f, p):
    for n in p.get("nics") or []:
        lab = {"interface": str(n.get("name") or "?"), "hardware": str(n.get("hw_label") or "")}
        f.add("network_up", "1 while the link has carrier.", 1 if n.get("up") else 0, **lab)
        mbit = _num(n.get("speed_mbit"))
        if n.get("up") and mbit:
            f.add("network_speed_bits_per_second", "Negotiated link speed.", mbit * 1e6, **lab)
        f.add("network_receive_bits_per_second", "Receive rate, RDMA included where counted.",
              n.get("rx_bps"), **lab)
        f.add("network_transmit_bits_per_second", "Transmit rate, RDMA included where counted.",
              n.get("tx_bps"), **lab)


def _disks(f, p):
    for d in p.get("disks") or []:
        lab = {"device": str(d.get("name") or "?"), "model": str(d.get("model") or "")}
        f.add("disk_read_bytes_per_second", "Disk read rate.", d.get("read_bps"), **lab)
        f.add("disk_write_bytes_per_second", "Disk write rate.", d.get("write_bps"), **lab)
        f.add("disk_temperature_celsius", "Disk temperature.", d.get("temp"), **lab)
        f.add("disk_used_ratio", "Space used on the largest mounted partition, 0-1.",
              _percent_ratio(d.get("used_pct")), **lab)


def _thermal(f, p):
    seen = {}
    for t in p.get("thermal") or []:
        source = str(t.get("hwname") or t.get("kind") or "")
        sensor = str(t.get("label") or "sensor")
        n = seen[(source, sensor)] = seen.get((source, sensor), 0) + 1
        if n > 1:
            sensor = f"{sensor}#{n}"
        f.add("sensor_temperature_celsius", "A thermal zone or hwmon temperature.", t.get("temp_c"),
              source=source, sensor=sensor)


    seen = {}
    for t in p.get("fans") or []:
        source, fan = str(t.get("hwname") or ""), str(t.get("label") or "fan")
        n = seen[(source, fan)] = seen.get((source, fan), 0) + 1
        f.add("fan_speed_rpm", "Speed of a fan the kernel reports, in revolutions per minute.", t.get("rpm"),
              source=source, fan=fan if n == 1 else f"{fan}#{n}")


def _power(f, p):
    for r in p.get("power_rails") or []:
        rail = str(r.get("label") or "?")
        f.add("power_rail_watts", "Board power rail (spbm).", r.get("watts"), rail=rail)
        f.add("power_rail_cap_watts", "Board power cap (spbm).", r.get("cap_w"), rail=rail)

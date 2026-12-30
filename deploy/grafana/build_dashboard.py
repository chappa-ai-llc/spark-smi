#!/usr/bin/env python3
"""Writes spark-smi-grafana.json, the Grafana dashboard for spark-smi's
Prometheus metrics (#24). Edit the panels here, never the JSON by hand:

    python3 deploy/grafana/build_dashboard.py

tests/test_grafana.py fails when the JSON and this script disagree, and when
a query names a metric spark-smi does not export.

The dashboard picks its Prometheus data source with a variable, so it needs
no edits on import and also works from Grafana's file provisioning. Nodes
are picked by spark-smi's own name (spark_smi_info's `node` label); every
query joins that label in, so legends name the node rather than host:port.
Stdlib only.
"""
import json
import sys
from pathlib import Path

OUT = Path(__file__).with_name("spark-smi-grafana.json")
DS = {"type": "prometheus", "uid": "${datasource}"}
INST = 'instance=~"$instance"'
GPU = INST + ',gpu=~"$gpu"'


def sel(metric, labels=INST):
    return f"spark_smi_{metric}{{{labels}}}"


def node(expr):
    """expr with spark_smi_info's `node` label joined in (info is always 1)."""
    return f"({expr}) * on(instance, job) group_left(node) {sel('info')}"


def target(expr, legend, ref="A", instant=False, fmt=None):
    t = {"datasource": DS, "refId": ref, "expr": expr, "legendFormat": legend}
    if instant:
        t.update(instant=True, range=False)
    if fmt:
        t["format"] = fmt
    return t


def targets(*pairs, **kw):
    return [target(e, l, chr(ord("A") + i), **kw) for i, (e, l) in enumerate(pairs)]


def thresholds(*steps):
    """steps: color, then (value, color) pairs."""
    out = [{"color": steps[0], "value": None}]
    out += [{"color": c, "value": v} for v, c in steps[1:]]
    return {"mode": "absolute", "steps": out}


GREEN = "green"
LOAD = thresholds(GREEN, (0.8, "orange"), (0.95, "red"))
HEAT = thresholds(GREEN, (75, "orange"), (85, "red"))


def override(match, props):
    kind = "byRegexp" if match.startswith("/") else "byName"
    return {"matcher": {"id": kind, "options": match},
            "properties": [{"id": k, "value": v} for k, v in props.items()]}


MIRROR = override("/transmit|write/", {"custom.transformMode": "negative-Y"})
DASHED = {"custom.lineStyle": {"fill": "dash", "dash": [10, 10]}, "custom.fillOpacity": 0}


def timeseries(title, tgts, unit, desc="", lo=None, hi=None, overrides=(), legend_calcs=("lastNotNull", "max"),
               no_value=None):
    defaults = {"unit": unit, "custom": {"lineWidth": 1, "fillOpacity": 10, "showPoints": "never",
                                         "spanNulls": False}}
    if no_value:
        defaults["noValue"] = no_value   # why the panel is empty, in place of "No data"
    if lo is not None:
        defaults["min"] = lo
    if hi is not None:
        defaults["max"] = hi
    return {"type": "timeseries", "title": title, "description": desc, "datasource": DS,
            "targets": tgts,
            "fieldConfig": {"defaults": defaults, "overrides": list(overrides)},
            "options": {"legend": {"displayMode": "table", "placement": "bottom",
                                   "calcs": list(legend_calcs)},
                        "tooltip": {"mode": "multi", "sort": "desc"}}}


def stat(title, tgts, unit, steps, desc="", lo=None, hi=None):
    defaults = {"unit": unit, "thresholds": steps, "color": {"mode": "thresholds"}}
    if lo is not None:
        defaults["min"] = lo
    if hi is not None:
        defaults["max"] = hi
    return {"type": "stat", "title": title, "description": desc, "datasource": DS, "targets": tgts,
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "colorMode": "value", "graphMode": "area", "textMode": "value_and_name",
                        "justifyMode": "auto", "orientation": "auto"}}


def timeline(title, tgts, desc="", unit="none", mappings=None, steps=None, continuous=False):
    defaults = {"unit": unit, "custom": {"fillOpacity": 80, "lineWidth": 0}}
    if continuous:
        defaults.update(min=0, max=1, color={"mode": "continuous-GrYlRd"})
    else:
        defaults.update(color={"mode": "thresholds"}, thresholds=steps or thresholds(GREEN))
    if mappings:
        defaults["mappings"] = mappings
    return {"type": "state-timeline", "title": title, "description": desc, "datasource": DS,
            "targets": tgts,
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {"showValue": "never", "mergeValues": not continuous, "rowHeight": 0.9,
                        "alignValue": "left", "legend": {"showLegend": False},
                        "tooltip": {"mode": "single"}}}


def bargauge(title, tgts, unit, steps, desc="", lo=None, hi=None):
    defaults = {"unit": unit, "thresholds": steps, "color": {"mode": "thresholds"}}
    if lo is not None:
        defaults["min"] = lo
    if hi is not None:
        defaults["max"] = hi
    return {"type": "bargauge", "title": title, "description": desc, "datasource": DS, "targets": tgts,
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "orientation": "horizontal", "displayMode": "gradient",
                        "showUnfilled": True, "valueMode": "color"}}


def flag_map(off, on, off_color, on_color):
    return [{"type": "value", "options": {
        "0": {"text": off, "color": off_color, "index": 0},
        "1": {"text": on, "color": on_color, "index": 1}}}]


def info_table():
    return {"type": "table", "title": "Nodes", "datasource": DS,
            "description": "One row per spark-smi agent Prometheus scrapes.",
            "targets": [target(sel("info"), "", instant=True, fmt="table")],
            "fieldConfig": {"defaults": {"unit": "none"}, "overrides": []},
            "options": {"showHeader": True, "cellHeight": "sm"},
            "transformations": [{"id": "organize", "options": {
                "excludeByName": {"Time": True, "Value": True, "__name__": True},
                "indexByName": {"node": 0, "model": 1, "version": 2, "instance": 3, "job": 4},
                "renameByName": {"node": "Node", "model": "Model", "version": "spark-smi",
                                 "instance": "Scraped at", "job": "Job"}}}]}


def sections():
    """[(row title, [(panel, width, height), ...]), ...] in page order."""
    gl = "{{node}} GPU {{gpu}}"
    return [
        ("Overview", [
            (stat("GPU load", targets((node(sel("gpu_utilization_ratio", GPU)), gl)),
                  "percentunit", LOAD, lo=0, hi=1), 4, 5),
            (stat("GPU temperature", targets((node(sel("gpu_temperature_celsius", GPU)), gl)),
                  "celsius", HEAT), 4, 5),
            (stat("GPU power", targets((node(sel("gpu_power_watts", GPU)), gl)),
                  "watt", thresholds(GREEN)), 4, 5),
            (stat("Memory used",
                  targets((node(f"{sel('memory_used_bytes')} / {sel('memory_total_bytes')}"), "{{node}}")),
                  "percentunit", LOAD, lo=0, hi=1,
                  desc="Used = total minus available. On unified-memory GPUs such as GB10 "
                       "this includes the GPU's memory."), 4, 5),
            (stat("CPU load",
                  targets((node(f"avg by (instance, job) ({sel('cpu_core_utilization_ratio')})"), "{{node}}")),
                  "percentunit", LOAD, lo=0, hi=1, desc="Average over every logical CPU."), 4, 5),
            (stat("Hottest sensor",
                  targets((node(f"max by (instance, job) ({sel('sensor_temperature_celsius')})"), "{{node}}")),
                  "celsius", HEAT, desc="The highest thermal zone or hwmon reading."), 4, 5),
            (info_table(), 24, 5),
        ]),
        ("CPU", [
            (timeseries("CPU load by core type",
                        targets((node(sel("cpu_cluster_utilization_ratio")), "{{node}} {{cluster}}")),
                        "percentunit", lo=0, hi=1,
                        desc="Average load of each CPU core type, such as Cortex-X925 and Cortex-A725."), 12, 8),
            (timeseries("CPU clock by core type",
                        targets((node(sel("cpu_cluster_frequency_hertz")), "{{node}} {{cluster}}")),
                        "hertz", lo=0), 12, 8),
            (timeline("CPU load per core",
                      targets((node(sel("cpu_core_utilization_ratio")), "{{node}} core {{core}}")),
                      unit="percentunit", continuous=True,
                      desc="Each row is one logical CPU; green is idle, red is fully busy."), 24, 10),
            (timeseries("Load average",
                        targets((node(sel("load_average")), "{{node}} {{period}}")), "short", lo=0), 12, 7),
            (timeseries("CPU temperature",
                        targets((node(sel("cpu_temperature_celsius")), "{{node}}")), "celsius"), 12, 7),
        ]),
        ("Memory", [
            (timeseries("Memory", targets(
                (node(sel("memory_used_bytes")), "{{node}} used"),
                (node(sel("memory_available_bytes")), "{{node}} available"),
                (node(sel("memory_cached_bytes")), "{{node}} cached"),
                (node(sel("memory_gpu_allocated_bytes")), "{{node}} GPU allocated"),
                (node(sel("memory_total_bytes")), "{{node}} total")),
                "bytes", lo=0, overrides=[override("/total/", DASHED)],
                desc="GPU allocated: unified memory the GPU driver holds (GB10)."), 12, 8),
            (timeseries("Swap", targets(
                (node(sel("swap_used_bytes")), "{{node}} used"),
                (node(sel("swap_total_bytes")), "{{node}} total")),
                "bytes", lo=0, overrides=[override("/total/", DASHED)]), 12, 8),
        ]),
        ("GPU", [
            (timeseries("GPU load", targets((node(sel("gpu_utilization_ratio", GPU)), gl)),
                        "percentunit", lo=0, hi=1), 12, 8),
            (timeseries("GPU temperature", targets((node(sel("gpu_temperature_celsius", GPU)), gl)),
                        "celsius"), 12, 8),
            (timeseries("GPU power and limit", targets(
                (node(sel("gpu_power_watts", GPU)), gl),
                (node(sel("gpu_power_limit_watts", GPU)), gl + " limit")),
                "watt", lo=0, overrides=[override("/limit/", DASHED)],
                desc="The dashed line is the power limit, where the GPU reports one."), 12, 8),
            (timeseries("GPU clocks", targets((node(sel("gpu_clock_hertz", GPU)), gl + " {{clock}}")),
                        "hertz", lo=0), 12, 8),
            (timeseries("GPU memory", targets(
                (node(sel("gpu_memory_used_bytes", GPU)), gl + " used"),
                (node(sel("gpu_memory_total_bytes", GPU)), gl + " total")),
                "bytes", lo=0, overrides=[override("/total/", DASHED)],
                desc="Discrete GPUs only. A unified-memory GPU such as GB10 shares system memory: "
                     "see Memory."), 12, 8),
            (timeseries("GPU PCIe", targets(
                (node(sel("gpu_pcie_bytes_per_second", GPU)), gl + " {{direction}}")),
                "Bps", overrides=[MIRROR], desc="Receive above the line, transmit below."), 12, 8),
            (timeseries("GPU fan", targets((node(sel("gpu_fan_ratio", GPU)), gl)),
                        "percentunit", lo=0, hi=1, desc="GPUs with a fan of their own."), 12, 8),
            (timeline("GPU throttle reasons",
                      targets((node(sel("gpu_throttled", GPU)), gl + " {{reason}}")),
                      mappings=flag_map("no", "throttled", "green", "red"),
                      desc="Red while the GPU is held back for that reason."), 12, 8),
        ]),
        ("Network", [
            (timeseries("Network throughput", targets(
                (node(sel("network_receive_bits_per_second")), "{{node}} {{interface}} receive"),
                (node(sel("network_transmit_bits_per_second")), "{{node}} {{interface}} transmit")),
                "bps", overrides=[MIRROR],
                desc="Receive above the line, transmit below. RDMA traffic is included where the "
                     "NIC counts it."), 24, 9),
            (timeseries("Link use", targets(
                (node(f"{sel('network_receive_bits_per_second')} / {sel('network_speed_bits_per_second')}"),
                 "{{node}} {{interface}} receive"),
                (node(f"{sel('network_transmit_bits_per_second')} / {sel('network_speed_bits_per_second')}"),
                 "{{node}} {{interface}} transmit")),
                "percentunit", lo=0, desc="Throughput as a share of the negotiated link speed."), 12, 8),
            (timeline("Link state", targets((node(sel("network_up")), "{{node}} {{interface}}")),
                      mappings=flag_map("down", "up", "red", "green")), 12, 8),
        ]),
        ("Disks", [
            (timeseries("Disk throughput", targets(
                (node(sel("disk_read_bytes_per_second")), "{{node}} {{device}} read"),
                (node(sel("disk_write_bytes_per_second")), "{{node}} {{device}} write")),
                "Bps", overrides=[MIRROR], desc="Reads above the line, writes below."), 12, 8),
            (timeseries("Disk temperature",
                        targets((node(sel("disk_temperature_celsius")), "{{node}} {{device}}")),
                        "celsius", desc="Only drives with a temperature sensor the kernel shows, "
                        "most NVMe drives; others have no series.",
                        no_value="No drive here reports a temperature"), 6, 8),
            (bargauge("Disk space used",
                      targets((node(sel("disk_used_ratio")), "{{node}} {{device}}"), instant=True),
                      "percentunit", thresholds(GREEN, (0.8, "orange"), (0.9, "red")), lo=0, hi=1,
                      desc="The largest mounted partition of each disk."), 6, 8),
        ]),
        ("Thermals", [
            (timeseries("Sensor temperatures",
                        targets((node(sel("sensor_temperature_celsius")), "{{node}} {{source}} {{sensor}}")),
                        "celsius", desc="Every thermal zone and hwmon temperature spark-smi finds."), 24, 10),
            (timeseries("Fan speed", targets((node(sel("fan_speed_rpm")), "{{node}} {{fan}}")),
                        "rotrpm", lo=0, desc="The machine's own fans, as the kernel reports them; a graphics "
                        "card's fan is under GPUs."), 24, 7),
        ]),
        ("Board power (spbm)", [
            (timeseries("Power rails", targets(
                (node(sel("power_rail_watts")), "{{node}} {{rail}}"),
                (node(sel("power_rail_cap_watts")), "{{node}} {{rail}} cap")),
                "watt", lo=0, overrides=[override("/ cap$/", DASHED)],
                desc="DGX Spark board power from the optional spbm driver; empty without it. "
                     "Dashed lines are the caps."), 24, 9),
        ]),
    ]


def layout(secs):
    """Grafana panels with ids and gridPos: a row header per section, then
    its panels left to right, wrapping at 24 columns."""
    panels, pid, y = [], 1, 0
    for title, items in secs:
        panels.append({"type": "row", "title": title, "id": pid, "collapsed": False, "panels": [],
                       "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}})
        pid, y = pid + 1, y + 1
        x, row_h = 0, 0
        for panel, w, h in items:
            if x + w > 24:
                x, y, row_h = 0, y + row_h, 0
            panel = dict(panel, id=pid, gridPos={"x": x, "y": y, "w": w, "h": h})
            panels.append(panel)
            pid, x, row_h = pid + 1, x + w, max(row_h, h)
        y += row_h
    return panels


def variables():
    def query(name, label, q, hide=0):
        return {"type": "query", "name": name, "label": label, "datasource": DS,
                "query": {"query": q, "refId": f"{name}-query"}, "definition": q,
                "refresh": 2, "multi": True, "includeAll": True, "sort": 1, "hide": hide,
                "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
                "options": [], "regex": ""}
    return {"list": [
        {"type": "datasource", "name": "datasource", "label": "Data source", "query": "prometheus",
         "refresh": 1, "hide": 0, "regex": "", "options": [],
         # Grafana's default data source: an empty "current" left the
         # picker blank after an import, and every panel said No data
         "current": {"selected": True, "text": "default", "value": "default"}},
        query("node", "Node", "label_values(spark_smi_info, node)"),
        # Hidden: the scrape targets of the picked nodes, which every query filters on.
        query("instance", "Instance", 'label_values(spark_smi_info{node=~"$node"}, instance)', hide=2),
        query("gpu", "GPU", 'label_values(spark_smi_gpu_utilization_ratio{instance=~"$instance"}, gpu)'),
    ]}


def dashboard():
    return {
        "id": None,
        "uid": "spark-smi",
        "title": "SPARK-SMI",
        "description": "spark-smi's Prometheus metrics: CPU, memory, GPU, network, disks, "
                       "thermals and board power, per node.",
        "tags": ["spark-smi", "nvidia", "gpu", "dgx-spark"],
        "editable": True,
        "graphTooltip": 1,
        "schemaVersion": 39,
        "time": {"from": "now-1h", "to": "now"},
        "refresh": "30s",
        "timezone": "browser",
        "templating": variables(),
        "annotations": {"list": []},
        "links": [{"title": "spark-smi", "type": "link", "targetBlank": True, "icon": "doc",
                   "url": "https://github.com/chappa-ai-llc/spark-smi#prometheus-and-grafana"}],
        "panels": layout(sections()),
    }


def text():
    return json.dumps(dashboard(), indent=2, ensure_ascii=False) + "\n"


def main():
    OUT.write_text(text(), encoding="utf-8")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

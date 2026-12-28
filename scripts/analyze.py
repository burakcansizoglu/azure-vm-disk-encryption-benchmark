"""Validate the three measure.ps1 summaries and render medians.csv and report.html."""

import argparse
import csv
import json
import math
import re
from datetime import datetime
from html import escape
from itertools import product
from pathlib import Path
from statistics import median

ROLES = {"VM1": (), "VM2": ("os",), "VM3": ("os", "data")}
VOLUMES = {"os": "OS disk (C:)", "data": "Data disk (F:)"}
PROFILES = {
    "rr": "Random read · 4 KiB · QD1",
    "rw": "Random write · 4 KiB · QD1",
    "sr": "Sequential read · 1 MiB · QD4",
    "sw": "Sequential write · 1 MiB · QD4",
}
# The order of the four measurements is part of the measure.ps1 wire format.
METRICS = {"iops": "IOPS", "mib_s": "MiB/s", "p99_ms": "ms", "cpu_pct": "%"}
JOBS = set(product((1, 2, 3), VOLUMES, PROFILES))
COLUMNS = ("vm", "volume", "workload", "metric", "unit", "n", "min", "median", "max",
           "delta_pct_vs_vm1", "delta_pct_vs_vm2")


def utc(value):
    # .NET round-trip timestamps have seven decimal places. Python 3.10 accepts six.
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,7})?(?:Z|\+00:00)", value):
        raise ValueError("expected an ISO 8601 UTC timestamp")
    whole, _, fraction = value.removesuffix("Z").removesuffix("+00:00").partition(".")
    return datetime.fromisoformat(f"{whole}.{fraction[:6]:0<6}+00:00")


def validate_run(run, vm):
    fields = {"vm", "os", "data", "cpu", "version", "started", "ended", "rows"}
    if not isinstance(run, dict) or set(run) != fields or run["vm"] != vm:
        raise ValueError("unexpected VM or summary fields")
    if not isinstance(run["cpu"], str) or not run["cpu"].strip():
        raise ValueError("missing CPU model")
    if not isinstance(run["version"], str) or not re.fullmatch(r"2\.3(?:\.\d+)*", run["version"]):
        raise ValueError("expected DiskSpd 2.3")
    for vol in VOLUMES:
        allowed = ("Aes128", "Aes256", "XtsAes128", "XtsAes256") if vol in ROLES[vm] else ("Off",)
        if run[vol] not in allowed:
            raise ValueError(f"unexpected {vol} encryption state")
    duration = (utc(run["ended"]) - utc(run["started"])).total_seconds()
    # Each invocation measures 10 s after warming up for 2 s. Allow timer jitter.
    if duration < len(JOBS) * 11.9:
        raise ValueError("time interval too short for 24 serial jobs")
    if not isinstance(run["rows"], list) or len(run["rows"]) != len(JOBS):
        raise ValueError("expected 24 jobs")
    seen = set()
    for index, row in enumerate(run["rows"], 1):
        if not isinstance(row, list) or len(row) != 7:
            raise ValueError(f"invalid row {index}")
        rnd, vol, kind, iops, rate, p99, cpu = row
        job = (rnd, vol, kind)
        if (type(rnd) is not int or not isinstance(vol, str) or not isinstance(kind, str)
                or job not in JOBS or job in seen):
            raise ValueError(f"unexpected or duplicate job at row {index}")
        seen.add(job)
        if any(type(x) not in (int, float) or not math.isfinite(x) for x in row[3:]):
            raise ValueError(f"invalid numeric measurement at row {index}")
        if iops <= 0 or rate <= 0 or p99 <= 0 or not 0 <= cpu <= 100:
            raise ValueError(f"out-of-range measurement at row {index}")
        # A 4 KiB I/O transfers 1/256 MiB. Both rates are rounded to 0.01.
        block_mib = 1 / 256 if kind.startswith("r") else 1
        if abs(iops * block_mib - rate) > 0.005001 * (1 + block_mib):
            raise ValueError(f"IOPS and MiB/s disagree for {kind} at row {index}")


def load_runs(source):
    runs = {}
    for vm in ROLES:
        path = source / f"{vm}-run.json"
        try:
            run = json.loads(path.read_text(encoding="utf-8-sig"))
            validate_run(run, vm)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
        runs[vm] = run
    if len({r["version"] for r in runs.values()}) != 1:
        raise ValueError("DiskSpd versions differ between VMs")
    return runs


def delta(value, baseline):
    return round(100 * (value - baseline) / baseline, 2) if baseline else None


def summarize(runs):
    stats = {}
    for vol, kind, metric in product(VOLUMES, PROFILES, METRICS):
        column = 3 + list(METRICS).index(metric)
        values = {vm: [row[column] for row in run["rows"] if row[1:3] == [vol, kind]]
                  for vm, run in runs.items()}
        for vm, series in values.items():
            mid = median(series)
            stats[vm, vol, kind, metric] = dict(
                vm=vm, volume=vol, workload=kind, metric=metric, unit=METRICS[metric],
                n=len(series), min=min(series), median=mid, max=max(series),
                delta_pct_vs_vm1=delta(mid, median(values["VM1"])),
                delta_pct_vs_vm2=delta(mid, median(values["VM2"])),
            )
    return stats


def signed(value):
    return "undefined" if value is None else f"{value:+.2f}%"


def chart(stats, vol, kind, metric):
    """Zero-based median bars with the values and observed spread in the same table."""
    series = [stats[vm, vol, kind, metric] for vm in ROLES]
    top = max(s["max"] for s in series)
    digits = 3 if metric == "p99_ms" else 2
    unit = METRICS[metric]
    title = "p99 latency (ms)" if metric == "p99_ms" else f"Rate ({unit})"
    parts = [f'<table><caption>{VOLUMES[vol]} · {PROFILES[kind]}<strong>{title}</strong></caption>',
             '<thead><tr><th scope="col">VM</th><th scope="col">Median</th>'
             '<th scope="col">Min – max</th><th scope="col">vs VM1</th></tr></thead><tbody>']
    for s in series:
        width = 100 * s["median"] / top
        parts.append(
            f'<tr><th scope="row">{s["vm"]}</th>'
            f'<td><b>{s["median"]:,.{digits}f}</b><span aria-hidden="true">'
            f'<i style="width:{width:.3f}%"></i></span></td>'
            f'<td>{s["min"]:,.{digits}f} – {s["max"]:,.{digits}f}</td>'
            f'<td>{signed(s["delta_pct_vs_vm1"])}</td></tr>')
    parts.append('</tbody></table>')
    return "".join(parts)


STYLE = """
*{box-sizing:border-box}
body{background:#f2f6fa;color:#10273d;font:1rem/1.5 system-ui,sans-serif;margin:0}
main{max-width:78rem;margin:auto;padding:clamp(.65rem,3vw,2.4rem)}
h1,h2,h3{line-height:1.2}h1{font-size:clamp(2rem,4vw,3rem);margin:.5rem 0}
h2{margin-top:2rem}p{max-width:82ch}
.pair{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,32rem),1fr));gap:1rem}
table{width:100%;border-spacing:0;background:white;font-size:clamp(.77rem,1.4vw,.95rem);
      font-variant-numeric:tabular-nums;text-align:right}
caption{text-align:left;padding:.8rem;background:#173954;color:white}
strong{display:block;color:#a6f1e0;font-size:1.1rem}
th,td{border-bottom:1px solid #d5e0e9;padding:.6rem clamp(.2rem,1vw,.7rem)}
th:first-child{text-align:left}td:nth-child(2){width:29%}
span,i{display:block;height:.5rem}span{background:#dce7f1;margin-top:.25rem}
i{background:#255f9a}tr:nth-child(2) i{background:#077062}tr:nth-child(3) i{background:#7846a1}
li{margin:.5rem 0;overflow-wrap:anywhere}
@media print{body{background:white}table,section{break-inside:avoid}*{print-color-adjust:exact}}
"""


def report(runs, stats):
    parts = [f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Azure disk I/O and guest encryption</title><style>{STYLE}</style></head>
<body><main><h1>Azure disk I/O and guest encryption</h1>
<p>Each of three Windows VMs ran 24 DiskSpd jobs. The OS and data files each held
1 GiB. One thread issued unbuffered I/O with write-through, with 2 seconds of warm-up and
10 seconds of measurement per job. QD is the number of outstanding requests.</p>
<h2>Verified guest volume states</h2>
<p>Off means BitLocker was off. Azure managed disk server-side encryption stays on.
The benchmark compares guest encryption configurations. It does not measure the cost of
Azure storage encryption.</p><ul>"""]
    for vm, run in runs.items():
        parts.append(f'<li><b>{vm}</b> · OS {run["os"]} · Data {run["data"]} · '
                     f'{escape(run["cpu"])} · DiskSpd {run["version"]}<br>'
                     f'{run["started"]} to {run["ended"]} (UTC)</li>')
    parts.append("""</ul><h2>What changed on the data disk?</h2>
<p>Both VM2 and VM3 used guest encryption on the OS disk. Only VM3 also encrypted
the data disk. Each change below is 100 × (VM3 median − VM2 median) / VM2 median.
Higher rates and lower latency are preferable.</p>
<table><caption>Data disk · VM3 compared with VM2</caption><thead><tr>
<th scope="col">Workload</th><th scope="col">Rate change</th>
<th scope="col">p99 change</th></tr></thead><tbody>""")
    for kind, title in PROFILES.items():
        rate = stats["VM3", "data", kind, "iops" if kind.startswith("r") else "mib_s"]
        latency = stats["VM3", "data", kind, "p99_ms"]
        parts.append(f'<tr><th scope="row">{title}</th>'
                     f'<td>{signed(rate["delta_pct_vs_vm2"])}</td>'
                     f'<td>{signed(latency["delta_pct_vs_vm2"])}</td></tr>')
    parts.append("""</tbody></table>
<p>One VM per configuration and three short rounds cannot isolate encryption overhead.
Host differences, background activity, caching, burst credits and disk or VM limits can
change the result. A similar rate can hide CPU cost or longer tail latency.</p>
<h2>All 72 jobs by disk and workload</h2>
<p>Each bar shows the median of three rounds. Each table runs from zero to its own
largest observation. The range gives the lowest and highest round values.
The p99 column uses the median of three per-run 99th percentiles. Positive changes
mean larger values relative to VM1. The accompanying medians.csv also includes
average whole-VM CPU usage for each job group.</p>""")
    for vol, label in VOLUMES.items():
        parts.append(f"<h3>{label}</h3>")
        for kind in PROFILES:
            parts.append('<section class="pair">')
            parts.append(chart(stats, vol, kind, "iops" if kind.startswith("r") else "mib_s"))
            parts.append(chart(stats, vol, kind, "p99_ms"))
            parts.append('</section>')
    parts.append('</main></body></html>')
    return "\n".join(parts)


def analyze(source, output):
    runs = load_runs(source)
    stats = summarize(runs)
    html = report(runs, stats)
    output.mkdir(parents=True, exist_ok=True)
    with (output / "medians.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(stats.values())
    (output / "report.html").write_text(html, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_dir", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    try:
        analyze(args.input_dir, args.output_dir)
    except (OSError, ValueError) as error:
        parser.error(str(error))

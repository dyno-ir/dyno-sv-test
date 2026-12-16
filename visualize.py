import argparse
import json
import math
import re
import shutil
import subprocess
import textwrap
from html import escape
from pathlib import Path

README_NAME = "README.md"
RESULTS_DIR = "results"
PLOTS_DIR = "plots"

METRICS = (
    ("cell_count", "Cell Count", "Cells", "cells"),
    ("synth_time", "Synthesis Time", "Time (s)", "time"),
    ("sim_time", "Simulation Time", "Time (s)", "time"),
)
COMPILE_METRIC = (
    "compile_time",
    "Dyno Compile Time",
    "Configure + build time (s)",
    "time",
)
COLORS = (
    "#2563eb",
    "#dc2626",
    "#16a34a",
    "#7c3aed",
    "#ea580c",
    "#0891b2",
    "#be123c",
    "#4d7c0f",
)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
PHASE_TIME_RE = re.compile(r"(?:^|[ ,])([0-9]+(?:\.[0-9]+)?)s$")


def _phase_times(log_path, targets):
    if not log_path.exists():
        return {}
    totals = {}
    section = None
    for raw in log_path.read_text(errors="replace").splitlines():
        line = ANSI_RE.sub("", raw).strip()
        if line.startswith("=== ") and line.endswith(" ==="):
            section = line[4:-4].strip()
            continue
        target = None
        body = line
        if ":" in line:
            head, rest = line.split(":", 1)
            head = head.strip()
            if head in targets:
                target, body = head, rest.strip()
        if target is None and section in targets:
            target = section
        if target is None:
            continue
        if body.startswith(("synth ", "result:", "sim programs:", "gl programs:")):
            continue
        match = PHASE_TIME_RE.search(body)
        if match:
            totals[target] = totals.get(target, 0.0) + float(match.group(1))
    return totals


def _program_run_time(target):
    total = 0.0
    for key in ("sim", "gl_sim"):
        sim = target.get(key)
        if not isinstance(sim, dict):
            continue
        for program in sim.get("programs") or []:
            elapsed = program.get("elapsed_s")
            if isinstance(elapsed, (int, float)):
                total += float(elapsed)
    return total


def _load_targets(artifact_dir):
    merged = {}
    for path in sorted(artifact_dir.glob("bench_*.json")):
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        merged.update(data.get("targets") or {})
    return merged


def load_runs(repo, source=None):
    runs_path = repo / "runs.json"
    if not runs_path.exists():
        return []
    records = json.loads(runs_path.read_text())
    if not isinstance(records, list):
        return []
    rows = []
    titles = {}
    for record in records:
        if not isinstance(record, dict) or not record.get("commit"):
            continue
        commit = record["commit"]
        artifact_dir = repo / "artifacts" / commit
        targets = _load_targets(artifact_dir)
        phase_times = _phase_times(
            artifact_dir / "Testing__Temporary__LastTest.log", set(targets)
        )
        cell_count = {}
        synth_time = {}
        sim_time = {}
        for name, target in targets.items():
            if not isinstance(target, dict):
                continue
            synth = target.get("synth") or {}
            techs = [tech for tech, value in synth.items() if isinstance(value, dict)]
            for tech in techs:
                value = synth[tech]
                series = name if len(techs) == 1 else f"{name}/{tech}"
                cells = value.get("cell_count")
                elapsed = value.get("elapsed_s")
                if isinstance(cells, (int, float)):
                    cell_count[series] = float(cells)
                if isinstance(elapsed, (int, float)):
                    synth_time[series] = float(elapsed)
            sim_time[name] = _program_run_time(target) + phase_times.get(name, 0.0)
        compile_s = record.get("compile_s")
        rows.append(
            {
                "commit": commit,
                "title": _commit_title(source, commit, titles) or _short_commit(commit),
                "timestamp": record.get("timestamp", ""),
                "compile_s": float(compile_s)
                if isinstance(compile_s, (int, float))
                else None,
                "metrics": {
                    "cell_count": cell_count,
                    "synth_time": synth_time,
                    "sim_time": sim_time,
                },
            }
        )
    return rows


def _series_names(rows, metric):
    return sorted(
        {
            series
            for row in rows
            for series, value in row["metrics"][metric].items()
            if isinstance(value, (int, float))
        }
    )


def _target_colors(rows):
    names = sorted(
        {
            series
            for row in rows
            for metric in ("cell_count", "synth_time", "sim_time")
            for series in row["metrics"][metric]
        }
    )
    return {name: COLORS[index % len(COLORS)] for index, name in enumerate(names)}


def _format_tick(value, kind):
    if kind == "cells":
        if abs(value) >= 1_000_000:
            return f"{value / 1_000_000:.1f}M"
        return f"{value:,.0f}"
    if value >= 10:
        return f"{value:.0f}s"
    if value >= 1:
        return f"{value:.1f}s"
    return f"{value:.2f}s"


def _format_value(value, kind):
    if kind == "cells":
        return f"{int(round(value)):,} cells"
    if value >= 60:
        return f"{value:.1f} s ({value / 60:.1f} min)"
    return f"{value:.2f} s"


def _format_point_label(value, kind):
    if kind == "cells":
        return f"{int(round(value)):,}"
    if value >= 10:
        return f"{value:.1f}s"
    return f"{value:.2f}s"


def _short_commit(commit):
    return commit[:7]


def _commit_title(source, commit, cache):
    if source is None:
        return None
    if commit not in cache:
        result = subprocess.run(
            ["git", "-C", str(source), "show", "-s", "--format=%s", commit],
            capture_output=True,
            text=True,
        )
        cache[commit] = result.stdout.strip() if result.returncode == 0 else ""
    return cache[commit] or None


def _slug(name):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name)


def _placeholder(title):
    width, height = 960, 220
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">
  <rect width="{width}" height="{height}" fill="#ffffff"/>
  <text x="82" y="42" font-family="ui-sans-serif, system-ui, -apple-system, 'Segoe UI', sans-serif" font-size="20" font-weight="600" fill="#111827">{escape(title)}</text>
  <text x="{width / 2:.1f}" y="126" text-anchor="middle" font-family="ui-sans-serif, system-ui, -apple-system, 'Segoe UI', sans-serif" font-size="14" fill="#6b7280">No data recorded yet. It will appear after the next benchmark run.</text>
</svg>
"""


def _nice_ticks(lo, hi):
    span = max(hi - lo, 1e-9)
    raw = span / 5
    magnitude = 10 ** math.floor(math.log10(raw))
    normalized = raw / magnitude
    step = (1 if normalized <= 1 else 2 if normalized <= 2 else 5 if normalized <= 5 else 10) * magnitude
    first = math.ceil(lo / step) * step
    ticks = []
    value = first
    while value <= hi + step * 1e-6:
        ticks.append(value)
        value += step
    return ticks or [lo, hi]


def _wrap_title(title, width):
    chars = max(6, int(width / 5.0))
    return textwrap.wrap(
        title, width=chars, break_long_words=True, break_on_hyphens=False
    ) or [title]


def render_chart(title, y_label, kind, items, color):
    width = 960
    left, right, top = 90, 90, 58
    if not items:
        return _placeholder(title)

    x0, x1 = left, width - right
    plot_height = 280
    count = len(items)
    spacing = (x1 - x0) / max(1, count - 1) if count > 1 else x1 - x0
    label_width = min(180.0, max(54.0, spacing * 0.92))
    wrapped = [_wrap_title(row["title"], label_width) for row, _ in items]
    max_lines = max(len(lines) for lines in wrapped) + 2
    bottom = max(94, 30 + (max_lines - 1) * 11)
    height = top + plot_height + bottom
    y0, y1 = top, top + plot_height
    values = [float(value) for _, value in items]
    lo, hi = min(values), max(values)
    if lo == hi:
        pad = max(abs(hi) * 0.05, 1.0)
    else:
        pad = (hi - lo) * 0.25
    lo -= pad
    hi += pad
    if min(values) >= 0 and lo < 0:
        lo = 0.0

    def y_of(value):
        return y1 - (value - lo) / (hi - lo) * (y1 - y0)

    tick_values = _nice_ticks(lo, hi)
    if count == 1:
        x_positions = [(x0 + x1) / 2]
    else:
        x_positions = [
            x0 + index * (x1 - x0) / (count - 1) for index in range(count)
        ]

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">',
        f'  <rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'  <g font-family="ui-sans-serif, system-ui, -apple-system, \'Segoe UI\', sans-serif">',
        f'    <text x="{left}" y="30" font-size="20" font-weight="600" fill="#111827">{escape(title)}</text>',
    ]

    for tick in tick_values:
        ty = y_of(tick)
        parts.extend(
            [
                f'    <line x1="{x0}" y1="{ty:.2f}" x2="{x1}" y2="{ty:.2f}" stroke="#e5e7eb" stroke-width="1"/>',
                f'    <text x="{x0 - 8}" y="{ty + 4:.2f}" text-anchor="end" font-size="11" fill="#4b5563">{escape(_format_tick(tick, kind))}</text>',
            ]
        )
    parts.extend(
        [
            f'    <line x1="{x0}" y1="{y1}" x2="{x1}" y2="{y1}" stroke="#374151" stroke-width="1"/>',
            f'    <text x="22" y="{(y0 + y1) / 2:.1f}" text-anchor="middle" font-size="12" fill="#374151" transform="rotate(-90 22 {(y0 + y1) / 2:.1f})">{escape(y_label)}</text>',
        ]
    )

    for index in range(count):
        row = items[index][0]
        px = x_positions[index]
        parts.append(
            f'    <line x1="{px:.2f}" y1="{y1}" x2="{px:.2f}" y2="{y1 + 4}" stroke="#374151" stroke-width="1"/>'
        )
        text_y = y1 + 15
        for offset, line in enumerate(wrapped[index]):
            parts.append(
                f'    <text x="{px:.2f}" y="{text_y + offset * 11:.2f}" text-anchor="middle" font-size="9" fill="#374151">{escape(line)}</text>'
            )
        meta_y = text_y + len(wrapped[index]) * 11
        parts.extend(
            [
                f'    <text x="{px:.2f}" y="{meta_y:.2f}" text-anchor="middle" font-size="8" fill="#6b7280">{escape(_short_commit(row["commit"]))}</text>',
                f'    <text x="{px:.2f}" y="{meta_y + 10:.2f}" text-anchor="middle" font-size="8" fill="#9ca3af">{escape(row["timestamp"][:10])}</text>',
            ]
        )

    points = []
    for index, (row, value) in enumerate(items):
        value = float(value)
        points.append((x_positions[index], y_of(value), row, value))
    if len(points) >= 2:
        coords = " ".join(f"{px:.2f},{py:.2f}" for px, py, _, _ in points)
        parts.append(
            f'    <polyline points="{coords}" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    for index, (px, py, row, value) in enumerate(points):
        tooltip = (
            f"{row['title']}\ncommit {row['commit']}\n{row['timestamp']}\n"
            f"{title}: {_format_value(value, kind)}"
        )
        label_y = py - 8 if py - 8 > y0 + 10 else py + 16
        if len(points) > 1 and index == 0:
            label_x, anchor = px + 6, "start"
        elif len(points) > 1 and index == len(points) - 1:
            label_x, anchor = px - 6, "end"
        else:
            label_x, anchor = px, "middle"
        parts.extend(
            [
                f'    <circle cx="{px:.2f}" cy="{py:.2f}" r="3.2" fill="{color}" stroke="#ffffff" stroke-width="1"><title>{escape(tooltip)}</title></circle>',
                f'    <text x="{label_x:.2f}" y="{label_y:.2f}" text-anchor="{anchor}" font-size="10" fill="#374151">{escape(_format_point_label(value, kind))}</text>',
            ]
        )

    parts.extend(["  </g>", "</svg>", ""])
    return "\n".join(parts)


def generate(repo, source=None):
    repo = Path(repo)
    rows = load_runs(repo, source)
    colors = _target_colors(rows)
    results = repo / RESULTS_DIR
    plots = results / PLOTS_DIR
    shutil.rmtree(plots, ignore_errors=True)
    plots.mkdir(parents=True, exist_ok=True)

    lines = [
        "# Dyno-SV Benchmark Results",
        "",
        "Generated from `runs.json` and `artifacts/` by `test/dyno-sv-test/visualize.py`.",
    ]
    latest = rows[-1] if rows else None
    if latest:
        lines.append(
            f"Latest run: `{_short_commit(latest['commit'])}` — {latest['title']} at `{latest['timestamp']}`."
        )

    for metric, title, y_label, kind in METRICS:
        lines.extend(["", f"## {title}"])
        for series in _series_names(rows, metric):
            items = [
                (row, row["metrics"][metric][series])
                for row in rows
                if series in row["metrics"][metric]
            ]
            filename = f"{metric}_{_slug(series)}.svg"
            svg = render_chart(
                title, y_label, kind, items, colors.get(series, COLORS[0])
            )
            (plots / filename).write_text(svg)
            lines.extend(
                [
                    "",
                    f"### {series}",
                    "",
                    f"![{series} {title.lower()}]({RESULTS_DIR}/{PLOTS_DIR}/{filename})",
                ]
            )

    _, compile_title, y_label, kind = COMPILE_METRIC
    compile_items = [
        (row, row["compile_s"]) for row in rows if row["compile_s"] is not None
    ]
    filename = f"{COMPILE_METRIC[0]}.svg"
    svg = render_chart(compile_title, y_label, kind, compile_items, COLORS[0])
    (plots / filename).write_text(svg)
    lines.extend(
        [
            "",
            f"## {compile_title}",
            "",
            f"![Dyno compile time]({RESULTS_DIR}/{PLOTS_DIR}/{filename})",
            "",
        ]
    )

    readme = repo / README_NAME
    readme.write_text("\n".join(lines))
    return [readme, results]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default=".")
    parser.add_argument("--source", default=None)
    args = parser.parse_args()
    generate(
        Path(args.repo).resolve(),
        Path(args.source).resolve() if args.source else None,
    )


if __name__ == "__main__":
    main()

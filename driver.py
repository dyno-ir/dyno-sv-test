import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

TEST_DIR = Path(__file__).resolve().parent
DESIGNS = TEST_DIR / "designs"
sys.path.insert(0, str(TEST_DIR))

import infra


def discover_targets():
    return sorted(
        path.name
        for path in DESIGNS.iterdir()
        if path.is_dir() and (path / "run.py").exists()
    )


def load_target(name):
    spec = importlib.util.spec_from_file_location(
        f"dyno_sv_target_{name}", DESIGNS / name / "run.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--targets", nargs="*")
    parser.add_argument(
        "--techs", nargs="*", default=["xilinx"], choices=["xilinx", "sky130"]
    )
    parser.add_argument("--synth-timeout", type=int, default=1800)
    parser.add_argument("--sim-timeout", type=int, default=3600)
    parser.add_argument("--gl-timeout", type=int, default=3600)
    parser.add_argument("--cosim-timeout", type=int, default=3600)
    parser.add_argument("--sim-cycles", type=int, default=100000)
    parser.add_argument("--gl-cycles", type=int, default=100000)
    parser.add_argument("--cosim-cycles", type=int, default=100000)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--benchmark", action="store_true")
    parser.add_argument(
        "--filter",
        action="append",
        default=[],
        metavar="GLOB",
        help="only run matching tasks (e.g. gl_sim:*)",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="skip matching tasks (e.g. coremark)",
    )
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out", default="bench.json")
    args = parser.parse_args()

    targets = discover_targets()
    if args.list:
        print("\n".join(targets))
        return 0
    selected = args.targets or targets
    if not selected:
        sys.stderr.write("no targets selected\n")
        return 1
    unknown = [name for name in selected if name not in targets]
    if unknown:
        sys.stderr.write(f"unknown targets: {', '.join(unknown)}\n")
        return 1
    args.workers = (
        1 if args.benchmark or os.environ.get("DYNO_BENCHMARK") == "1" else args.workers
    )
    if args.workers is None:
        args.workers = int(os.environ.get("DYNO_WORKERS", infra.available_cpus()))
    args.workers = max(1, args.workers)
    infra.DRY_RUN = args.dry_run
    tasks = []
    errors = {}
    for name in selected:
        try:
            target_tasks = load_target(name).tasks(args)
            tasks.extend(infra.select_tasks(target_tasks, f"{name}:target", args))
        except Exception as exc:
            errors[name] = exc
            infra.progress(f"{name}: could not schedule: {exc}")
    results = infra.Scheduler(args.workers).run(tasks)
    outputs = {}
    failed = False
    for name in selected:
        outcome = results.get(f"{name}:target")
        if outcome is None or outcome.data is None:
            outcome = infra.failed_target(name, errors.get(name))
        outputs[name] = outcome.data.to_dict()
        if not args.dry_run:
            infra.progress(
                f"{name}: result: {infra.status_text(outcome.status)}"
            )
            failed = failed or not outcome.passed
    if not args.dry_run:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        report = {"targets": outputs}
        if args.filter or args.exclude:
            report["selection"] = {"filter": args.filter, "exclude": args.exclude}
        path.write_text(json.dumps(report, indent=2) + "\n")
        return 1 if failed else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import visualize

MEMORY_FREE_MIN = 0.25
MAX_ARTIFACT_BYTES = 100 * 1024 * 1024
SUBMODULE_UPDATE = ("submodule", "update", "--init", "--recursive", "--checkout")
ARTIFACTS_CONFIG = Path(__file__).resolve().parent / "artifacts.json"


def busy_jiffies():
    with open("/proc/stat") as stream:
        values = [int(value) for value in stream.readline().split()[1:]]
    return sum(values) - values[3] - values[4]


def memory_free():
    with open("/proc/meminfo") as stream:
        values = {
            key.rstrip(":"): int(value)
            for key, value, *_ in map(str.split, stream)
        }
    return values["MemAvailable"] / values["MemTotal"]


def system_busy(base, start, args):
    elapsed = time.monotonic() - start
    return (busy_jiffies() - base) / (
        elapsed * os.sysconf("SC_CLK_TCK")
    ) > args.cores + args.margin


def run_command(cmd, cwd, log, args):
    env = os.environ.copy()
    env["DYNO_WORKERS"] = str(args.cores)
    env["CTEST_PARALLEL_LEVEL"] = str(args.cores)
    env["DYNO_BENCHMARK"] = "1" if args.cores == 1 else "0"
    with open(log, "w") as stream:
        proc = subprocess.Popen(
            cmd, cwd=str(cwd), stdout=stream, stderr=subprocess.STDOUT, env=env
        )
        base, start = busy_jiffies(), time.monotonic()
        while proc.poll() is None:
            try:
                proc.wait(timeout=args.poll)
            except subprocess.TimeoutExpired:
                if system_busy(base, start, args):
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    return None, "busy"
    return proc.returncode, None


def git(repo, *args, check=True):
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True
    )
    if check and result.returncode:
        raise SystemExit(result.stderr.strip())
    return result.stdout.strip()


def store_artifact(src, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    compressed = dest.with_name(dest.name + ".zst")
    if src.stat().st_size <= MAX_ARTIFACT_BYTES:
        compressed.unlink(missing_ok=True)
        shutil.copy2(src, dest)
        return dest
    dest.unlink(missing_ok=True)
    result = subprocess.run(
        ["zstd", "-19", "-T0", "-q", "-f", str(src), "-o", str(compressed)],
        capture_output=True,
        text=True,
    )
    if result.returncode or compressed.stat().st_size > MAX_ARTIFACT_BYTES:
        compressed.unlink(missing_ok=True)
        reason = result.stderr.strip() or "compressed size exceeds limit"
        sys.stderr.write(f"dropping oversized artifact {src}: {reason}\n")
        return None
    return compressed


class BenchRunner:
    def __init__(self, args):
        self.args = args
        self.repo = Path(args.repo).resolve()
        self.source = Path(args.source).resolve()
        self.workdir = Path(args.workdir).resolve()
        self.runs = self.repo / "runs.json"
        self.records = json.loads(self.runs.read_text()) if self.runs.exists() else []
        if not isinstance(self.records, list):
            raise SystemExit(f"expected a list in {self.runs}")
        artifacts = (
            json.loads(ARTIFACTS_CONFIG.read_text())
            if ARTIFACTS_CONFIG.exists()
            else {}
        )
        self.patterns = artifacts.get("artifacts", [])
        self.result_patterns = artifacts.get("results", [])

    def copy_result_artifacts(self, tmp):
        if tmp is None:
            return []
        root = self.repo / visualize.RESULTS_DIR
        for pattern in self.result_patterns:
            prefix_parts = []
            for part in Path(pattern).parts:
                if any(char in part for char in "*?["):
                    break
                prefix_parts.append(part)
            prefix = Path(*prefix_parts) if prefix_parts else None
            for search_root in (tmp, self.workdir, self.source):
                for path in search_root.glob(pattern):
                    if not path.is_file():
                        continue
                    rel = path.relative_to(search_root)
                    if prefix is not None:
                        rel = rel.relative_to(prefix)
                    store_artifact(path, root / rel)
        return [root] if root.exists() else []

    def record(self, commit, duration, status, tmp=None, compile_s=None):
        tests = []
        if tmp and (tmp / "junit.xml").exists():
            for case in ET.parse(tmp / "junit.xml").getroot().iter("testcase"):
                failed = any(child.tag in ("failure", "error") for child in case)
                tests.append(
                    {
                        "id": case.get("name", ""),
                        "status": "failed" if failed else "passed",
                    }
                )
        timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        record = {
            "timestamp": timestamp,
            "commit": commit,
            "duration_s": duration,
            "status": status,
            "tests": tests,
        }
        if compile_s is not None:
            record["compile_s"] = compile_s
        self.records.append(record)
        self.runs.write_text(json.dumps(self.records, indent=2) + "\n")
        dest = self.repo / "artifacts" / commit if tmp else None
        if dest:
            shutil.rmtree(dest, ignore_errors=True)
            dest.mkdir(parents=True)
            for pattern in self.patterns:
                for root in (tmp, self.workdir):
                    for path in root.glob(pattern):
                        if path.is_file():
                            store_artifact(
                                path, dest / "__".join(path.relative_to(root).parts)
                            )
        staged = [self.runs] + ([dest] if dest else []) + self.copy_result_artifacts(tmp)
        rels = [str(path.relative_to(self.repo)) for path in staged]
        if not self.args.no_viz:
            try:
                rels.extend(
                    str(path.relative_to(self.repo))
                    for path in visualize.generate(self.repo, self.source)
                )
            except Exception as exc:
                sys.stderr.write(f"visualization failed: {exc}\n")
        git(self.repo, "add", "-A", "--", *rels)
        if (
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.repo),
                    "diff",
                    "--cached",
                    "--quiet",
                    "--",
                    *rels,
                ]
            ).returncode
            == 0
        ):
            return
        source_subject = git(
            self.source, "show", "-s", "--format=%s", commit, check=False
        )
        short_commit = commit[:7]
        if source_subject:
            message = f'bench: "{source_subject}" {short_commit}'
        else:
            message = f"bench: {short_commit}"
        source_body = git(
            self.source, "show", "-s", "--format=%b", commit, check=False
        )
        if source_body:
            message += f"\n\n{source_body}"
        git(self.repo, "commit", "-m", message, "--", *rels)
        git(self.repo, "push")

    def run_commit(self, commit):
        git(self.source, "checkout", commit)
        git(self.source, *SUBMODULE_UPDATE)
        shutil.rmtree(self.workdir, ignore_errors=True)
        build_start = time.monotonic()
        for command in (
            ["cmake", "-S", str(self.source), "-B", str(self.workdir)]
            + shlex.split(self.args.configure_args),
            ["cmake", "--build", str(self.workdir)] + shlex.split(self.args.build_args),
        ):
            result = subprocess.run(command, capture_output=True, text=True)
            if result.returncode:
                sys.stderr.write(result.stdout + result.stderr)
                compile_s = time.monotonic() - build_start
                self.record(commit, compile_s, "failed", compile_s=compile_s)
                return result.returncode
        compile_s = time.monotonic() - build_start
        with tempfile.TemporaryDirectory(prefix="bench-") as tmp:
            tmp = Path(tmp)
            junit = tmp / "junit.xml"
            start = time.monotonic()
            rc, reason = run_command(
                [
                    "ctest",
                    "--output-junit",
                    str(junit),
                    *shlex.split(self.args.ctest_args),
                ],
                self.workdir,
                tmp / "ctest.log",
                self.args,
            )
            if rc is None and reason == "busy":
                return None
            self.record(
                commit,
                time.monotonic() - start,
                "failed" if rc else "passed",
                tmp,
                compile_s=compile_s,
            )
        return rc

    def run(self):
        if os.getloadavg()[0] > self.args.margin or memory_free() < MEMORY_FREE_MIN:
            return 0
        if git(self.source, "status", "--porcelain"):
            raise SystemExit("working tree is not clean")
        branch = git(
            self.source, "symbolic-ref", "--short", "HEAD", check=False
        ) or git(
            self.source,
            "symbolic-ref",
            "--short",
            "refs/remotes/origin/HEAD",
            check=False,
        )
        if not branch:
            raise SystemExit("cannot determine source branch")
        branch = (
            branch.split("/", 1)[1] if branch.startswith("refs/remotes/") else branch
        )
        git(self.source, "checkout", branch)
        git(self.source, "pull", "--ff-only")
        rev_args = ["--reverse"]
        if self.args.since:
            rev_args.append(f"--since={self.args.since}")
        commits = git(self.source, "rev-list", *rev_args, "HEAD").splitlines()
        recorded = {record.get("commit") for record in self.records}
        failed = False
        try:
            for commit in commits:
                if commit in recorded:
                    continue
                rc = self.run_commit(commit)
                if rc is None:
                    return 0
                failed = failed or rc != 0
            return int(failed)
        finally:
            shutil.rmtree(self.workdir, ignore_errors=True)
            git(self.source, "checkout", branch, check=False)
            git(self.source, *SUBMODULE_UPDATE, check=False)
            git(self.source / "test/dyno-sv-test", "checkout", "main", check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name, value in (
        ("--repo", "."),
        ("--source", "."),
        ("--configure-args", ""),
        ("--build-args", "--parallel"),
        ("--ctest-args", ""),
        ("--margin", 0.5),
        ("--poll", 60.0),
    ):
        parser.add_argument(name, default=value, type=type(value))
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--cores", type=int, default=1)
    parser.add_argument("--since", default=None)
    parser.add_argument(
        "--no-viz",
        dest="no_viz",
        action="store_true",
        help="disable generation of README/results visualizations",
    )
    raise SystemExit(BenchRunner(parser.parse_args()).run())

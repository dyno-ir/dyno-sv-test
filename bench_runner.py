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

MEMORY_FREE_MIN = 0.25


def busy_jiffies():
    with open("/proc/stat") as f:
        values = [int(x) for x in f.readline().split()[1:]]
    return sum(values) - values[3] - values[4]


def memory_free():
    with open("/proc/meminfo") as f:
        values = {}
        for line in f:
            name, value = line.split(":", 1)
            values[name] = int(value.split()[0])
    return values["MemAvailable"] / values["MemTotal"]


def system_busy(base, start, args):
    elapsed = time.monotonic() - start
    cpu = (busy_jiffies() - base) / (elapsed * os.sysconf("SC_CLK_TCK"))
    return cpu > args.cores + args.margin


def run_command(cmd, cwd, log, args):
    with open(log, "w") as stream:
        proc = subprocess.Popen(
            cmd, cwd=str(cwd), stdout=stream, stderr=subprocess.STDOUT
        )
        base, start = busy_jiffies(), time.monotonic()
        clk = os.sysconf("SC_CLK_TCK")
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


SUBMODULE_UPDATE = ("submodule", "update", "--init", "--recursive", "--checkout")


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
        path = self.repo / "artifacts.json"
        self.patterns = (
            json.loads(path.read_text())["artifacts"] if path.exists() else []
        )

    def record(self, commit, duration, status, tmp=None):
        tests = (
            [
                {
                    "id": case.get("name", ""),
                    "status": (
                        "failed"
                        if any(child.tag in ("failure", "error") for child in case)
                        else "passed"
                    ),
                }
                for case in ET.parse(tmp / "junit.xml").getroot().iter("testcase")
            ]
            if tmp and (tmp / "junit.xml").exists()
            else []
        )
        self.records.append(
            {
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "commit": commit,
                "duration_s": duration,
                "status": status,
                "tests": tests,
            }
        )
        self.runs.write_text(json.dumps(self.records, indent=2) + "\n")
        dest = self.repo / "artifacts" / commit if tmp else None
        if dest:
            shutil.rmtree(dest, ignore_errors=True)
            dest.mkdir(parents=True)
            for pattern in self.patterns:
                for root in (tmp, self.workdir):
                    for path in root.glob(pattern):
                        if path.is_file():
                            shutil.copy2(
                                path,
                                dest / "__".join(path.relative_to(root).parts),
                            )
        rels = [
            str(path.relative_to(self.repo))
            for path in [self.runs] + ([dest] if dest else [])
        ]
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
        git(
            self.repo,
            "commit",
            "-m",
            f"bench: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
            "--",
            *rels,
        )
        git(self.repo, "push")

    def run_commit(self, commit):
        git(self.source, "checkout", commit)
        git(self.source, *SUBMODULE_UPDATE)
        shutil.rmtree(self.workdir, ignore_errors=True)
        start = time.monotonic()
        for cmd in (
            ["cmake", "-S", str(self.source), "-B", str(self.workdir)]
            + shlex.split(self.args.configure_args),
            ["cmake", "--build", str(self.workdir)] + shlex.split(self.args.build_args),
        ):
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode:
                sys.stderr.write(result.stdout + result.stderr)
                self.record(commit, time.monotonic() - start, "failed")
                return result.returncode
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
            )
        return rc

    def run(self):
        if os.getloadavg()[0] > self.args.margin or memory_free() < MEMORY_FREE_MIN:
            return 0
        if git(self.source, "status", "--porcelain"):
            raise SystemExit("working tree is not clean")
        branch = git(self.source, "symbolic-ref", "--short", "HEAD", check=False)
        if not branch:
            branch = git(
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
        commits = git(self.source, "rev-list", "--reverse", "HEAD").splitlines()
        recorded = {run.get("commit") for run in self.records}
        failed = False
        try:
            for commit in (c for c in commits if c not in recorded):
                rc = self.run_commit(commit)
                if rc is None:
                    return 0
                failed = failed or rc != 0
            return int(failed)
        finally:
            shutil.rmtree(self.workdir, ignore_errors=True)
            git(self.source, "checkout", branch, check=False)
            git(self.source, *SUBMODULE_UPDATE, check=False)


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
    raise SystemExit(BenchRunner(parser.parse_args()).run())

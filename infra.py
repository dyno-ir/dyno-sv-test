import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections import Counter
from contextvars import ContextVar
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Callable

TEST_DIR = Path(__file__).resolve().parent
PROGRAMS_DIR = TEST_DIR / "programs"
DYNO_ROOT = Path(os.environ.get("DYNO_ROOT", TEST_DIR.parent.parent))
DYNO_BUILD = Path(os.environ.get("DYNO_BUILD", DYNO_ROOT / "build"))
DYNO_WORK = Path(os.environ.get("DYNO_WORK", DYNO_ROOT / "work"))
DYNO_SV = DYNO_BUILD / "tools" / "dyno-sv" / "dyno-sv"
FLOW = DYNO_ROOT / "tools" / "dyno-opt" / "dyno-ir" / "flow.dyno"
RTL_SIM_FLOW = DYNO_ROOT / "tools" / "dyno-sv" / "dyno-ir" / "rtl_sim_flow.dyno"
GL_SIM_FLOW = DYNO_ROOT / "tools" / "dyno-sv" / "dyno-ir" / "gl_sim_flow.dyno"
SKY130 = DYNO_ROOT / "tools" / "dyno-opt" / "dyno-ir" / "sky130_fd_sc_hd.dyno"
EXAMPLE_MEMORIES = (
    DYNO_ROOT / "tools" / "dyno-opt" / "dyno-ir" / "example_memories.dyno"
)
XILINX = DYNO_ROOT / "tools" / "dyno-opt" / "dyno-ir" / "xilinx"
SLANG = [
    "--allow-use-before-declare",
    "--single-unit",
    "--relax-enum-conversions",
    "--allow-hierarchical-const",
    "--allow-multi-driven-locals",
    "--std",
    "1800-2023",
    "--allow-toplevel-iface-ports",
    "--default-lifetime-automatic",
]
RISCV_PREFIXES = (
    "riscv32-elf-",
    "riscv32-unknown-elf-",
    "riscv64-elf-",
    "riscv64-unknown-elf-",
)
RISCV_PREFIX = next(
    (prefix for prefix in RISCV_PREFIXES if shutil.which(f"{prefix}gcc")),
    RISCV_PREFIXES[0],
)
RISCV_GCC = f"{RISCV_PREFIX}gcc"
RISCV_AS = f"{RISCV_PREFIX}as"
RISCV_LD = [f"{RISCV_PREFIX}ld", "-m", "elf32lriscv"]
RISCV_OBJCOPY = f"{RISCV_PREFIX}objcopy"
DRY_RUN = False
MMIO_BASE = 0x10000000
HALT_ADDR = 0x90000000
PRIO_COREMARK = 1000
PRIO_SYNTH = 900
PRIO_TB = 800
PRIO_PROGRAM = 200
PRIO_BUILD = 100
PRIO_FINAL = 0
PASSED = "passed"
FAILED = "failed"
PARTIAL = "partial"
TIMEOUT = "timeout"
_COLORS = {
    PASSED: "\033[32m",
    FAILED: "\033[31m",
    TIMEOUT: "\033[31m",
    PARTIAL: "\033[33m",
}
_RESET = "\033[0m"
_CURRENT_TARGET = ContextVar("dyno_sv_test_target", default=None)


class Record:
    defaults = {}

    def __init__(self, *values, **kwargs):
        self.__dict__.update(self.defaults)
        self.__dict__.update(zip(type(self).fields, values))
        self.__dict__.update(kwargs)

    def to_dict(self):
        return compact(vars(self))


def available_cpus():
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:
        return os.cpu_count() or 1


def compact(value):
    if isinstance(value, Record):
        return compact(vars(value))
    if isinstance(value, dict):
        return {key: compact(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [compact(item) for item in value]
    return value


@dataclass
class Result:
    status: str = PASSED
    elapsed_s: float = 0.0
    log: str | None = None
    error: str | None = None
    returncode: int | None = None
    data: Any = None

    @property
    def passed(self):
        return self.status == PASSED


@dataclass
class Task:
    name: str
    run: Callable[[dict[str, Result]], Result]
    deps: tuple[str, ...] = ()
    priority: int = 0


class BuiltProgram(Record):
    fields = "name bin elf mmio halt cycles benchmark allow_partial allow_partial_gl ".split()


class SynthResult(Record):
    fields = "status tech netlist cells cell_count elapsed_s log error ".split()


class JobResult(Record):
    fields = "name index status returncode log elapsed_s".split()
    defaults = {
        "summary": None,
        "output": None,
        "cycles": None,
        "benchmark": False,
        "allow_partial": False,
        "mismatch_lines": 0,
        "instret": None,
        "error": None,
    }


class SimResult(Record):
    fields = "status programs summary mismatch_lines phase error".split()


class Mismatch(Record):
    fields = "name reason".split()


class Comparison(Record):
    fields = "status mismatches".split()


class TargetResult(Record):
    fields = "name synth sim gl_sim comparison status".split()


class Command(Record):
    fields = "name args program cycles summary_prefix allow_partial work timeout log_prefix progress_prefix index total ".split()
    defaults = {
        "program": None,
        "cycles": None,
        "summary_prefix": None,
        "allow_partial": False,
    }


class RunSpec(Record):
    fields = "binary dyno top work timeout log_prefix progress_prefix default_cycles cycle_cap summary_prefix partial_field ".split()
    defaults = {
        "progress_prefix": "sim programs",
        "default_cycles": 100000,
        "cycle_cap": None,
        "summary_prefix": None,
        "partial_field": "allow_partial",
    }


class ProgramRun(Record):
    fields = "program build_name tb_name spec index total".split()


class TbBuild(Record):
    fields = "deps harness include_dir out work timeout log label ".split()


class CheckpointBuild(Record):
    fields = "deps tech checkpoint work top_regex timeout".split()


class SynthSpec(Record):
    fields = "flow files out work timeout top log".split()


class RtlSynth(Record):
    fields = "files work top_regex timeout header design top_name label ".split()
    defaults = {
        "header": "sim_header.h",
        "design": "design.dyno",
        "top_name": "Top",
        "label": "RTL elaboration",
    }


class GlSynth(Record):
    fields = "tech files work timeout top_regex".split()


class GlFlow(Record):
    fields = "tech checkpoint work top_regex header design".split()
    defaults = {"header": "sim_header.h", "design": "design2.dyno"}


class GenericTarget(Record):
    fields = "name files top sim_top harness summary_prefix programs gl_programs build_program ".split()


TECH = {
    "xilinx": (
        XILINX / "flipflops.dyno",
        XILINX / "memories.dyno",
        "flow_completeFlowFPGA_tgt_specific",
    ),
    "sky130": (SKY130, EXAMPLE_MEMORIES, "flow_completeFlow_tgt_specific"),
}


class TaskGraph:
    def __init__(self, prefix):
        self.prefix = prefix
        self.tasks = []

    def add(self, suffix, run, deps=(), priority=0):
        name = f"{self.prefix}:{suffix}"
        self.tasks.append(Task(name, run, tuple(deps), priority))
        return name


def select_tasks(tasks, final, args):
    if not args.filter and not args.exclude:
        return tasks

    def matches(name, patterns):
        return any(fnmatchcase(f":{name}", f"*:{pattern}") for pattern in patterns)

    by_name = {task.name: task for task in tasks}
    deps = tuple(
        dep
        for dep in by_name[final].deps
        if (not args.filter or matches(dep, args.filter))
        and not matches(dep, args.exclude)
    )
    if not deps:
        raise RuntimeError("no tasks selected")
    by_name[final] = replace(by_name[final], deps=deps)
    needed = set()
    pending = [final]
    while pending:
        name = pending.pop()
        if name not in needed:
            needed.add(name)
            pending.extend(by_name[name].deps)
    return [task for name, task in by_name.items() if name in needed]


def program_jobs(results, names):
    return [results[name].data for name in names if name in results]


def _run_task(task, results):
    token = _CURRENT_TARGET.set(task.name.split(":", 1)[0])
    try:
        return task.run(results)
    finally:
        _CURRENT_TARGET.reset(token)


class Scheduler:
    def __init__(self, workers=None):
        self.workers = max(
            1, int(workers or os.environ.get("DYNO_WORKERS", available_cpus()))
        )

    def run(self, tasks):
        if not tasks:
            return {}
        names = {task.name for task in tasks}
        for task in tasks:
            for dependency in task.deps:
                if dependency not in names:
                    raise ValueError(f"unknown task {dependency}")
        remaining = list(tasks)
        results = {}
        running = {}
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            while remaining or running:
                ready = [
                    task
                    for task in remaining
                    if all(dep in results for dep in task.deps)
                ]
                ready.sort(key=lambda task: (-task.priority, task.name))
                while ready and len(running) < self.workers:
                    task = ready.pop(0)
                    remaining.remove(task)
                    started = time.monotonic()
                    running[pool.submit(_run_task, task, results)] = (task, started)
                if not running:
                    break
                done, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in done:
                    task, started = running.pop(future)
                    try:
                        result = future.result()
                    except Exception as exc:
                        result = Result(
                            FAILED, 0.0, None, f"{type(exc).__name__}: {exc}"
                        )
                    if not isinstance(result, Result):
                        result = Result(data=result)
                    if not result.elapsed_s:
                        result.elapsed_s = time.monotonic() - started
                    results[task.name] = result
        return results


def status_text(status):
    label = "passed" if status == PASSED else status
    color = _COLORS.get(status)
    return (
        f"{color}{label}{_RESET}" if color and not os.environ.get("NO_COLOR") else label
    )


def progress(message, target=None):
    if DRY_RUN:
        return
    target = target if target is not None else _CURRENT_TARGET.get()
    if target:
        message = f"{target}: {message}"
    print(message, file=sys.stderr, flush=True)


def phase(label, result, extra=None):
    text = f"{label}: {result.elapsed_s:.1f}s"
    if extra:
        text += f", {extra}"
    if not result.passed:
        text += f", {status_text(result.status)}"
    progress(text)


def parse_error(log):
    path = Path(log)
    lines = path.read_text(errors="replace").splitlines() if path.exists() else []
    return next(
        (
            line.strip()
            for line in lines
            if any(key in line for key in ("error:", "fatal", "unsupported"))
        ),
        None,
    )


def run(cmd, log, cwd, timeout):
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = shlex.split(cmd) if isinstance(cmd, str) else [str(value) for value in cmd]
    if DRY_RUN:
        target = _CURRENT_TARGET.get()
        prefix = f"{target}: " if target else ""
        print(f"{prefix}CMD: {shlex.join(argv)}", flush=True)
        return Result(PASSED, 0.0, str(log))
    start = time.monotonic()
    try:
        with open(log, "w") as stream:
            proc = subprocess.run(
                argv,
                cwd=str(cwd),
                stdout=stream,
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
    except subprocess.TimeoutExpired:
        return Result(
            TIMEOUT, time.monotonic() - start, str(log), parse_error(log), 124
        )
    return Result(
        PASSED if proc.returncode == 0 else FAILED,
        time.monotonic() - start,
        str(log),
        parse_error(log) if proc.returncode else None,
        proc.returncode,
    )


def parse_cells(path, tech):
    if not Path(path).exists():
        return {}
    pattern = (
        re.compile(r"^\s*(sky130_fd_sc_hd__\w+)")
        if tech == "sky130"
        else re.compile(r"^\s*(LUT\d+|FD\w+|RAM\w+|Constant\d+)")
    )
    counts = Counter()
    for line in Path(path).read_text(errors="replace").splitlines():
        match = pattern.match(line)
        if match:
            counts[match.group(1)] += 1
    return dict(counts)


def write_script(path, lines):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path


def make_rtl_flow(spec):
    text = RTL_SIM_FLOW.read_text()
    text = text.replace(
        '"path": "sim_header.h"', f'"path": "{Path(spec.work) / spec.header}"'
    )
    text = text.replace('"topName": "Top"', f'"topName": "{spec.top_name}"')
    text = text.replace(
        '"path": "design.dyno"', f'"path": "{Path(spec.work) / spec.design}"'
    )
    if spec.top_regex:
        text = text.replace(
            "meta.CHECK_PASS\nDUMP_SIM_HEADER_PASS",
            f'meta.SELECT_MODULES_PASS op.map("regex": "{spec.top_regex}")\nmeta.CHECK_PASS\nmeta.DUMP_SIM_HEADER_PASS',
        )
    return write_script(Path(spec.work) / "rtl_flow.dyno", text.splitlines())


def make_gl_synth_flow(tech, work, top_regex):
    flipflops, memories, flow = TECH[tech]
    return write_script(
        Path(work) / "gl_synth_flow.dyno",
        [
            'op.CALL core.symbol("flow_completeFlow_generic")',
            f'meta.PARSE_DYNO_PASS op.map("path": "{flipflops}", "newModulesActive": "0")',
            f'meta.PARSE_DYNO_PASS op.map("path": "{memories}", "newModulesActive": "0")',
            "meta.POPULATE_INLINE_CACHES_PASS",
            f'op.CALL core.symbol("{flow}")',
            f'meta.SELECT_MODULES_PASS op.map("regex": "{top_regex}")',
        ],
    )


def make_gl_sim_flow(spec):
    flipflops, memories, _ = TECH[spec.tech]
    text = GL_SIM_FLOW.read_text()
    replacements = {
        '"post_lower_cfg.dyno"': f'"{spec.checkpoint}"',
        '"tools/dyno-opt/dyno-ir/xilinx/flipflops.dyno"': f'"{flipflops}"',
        '"tools/dyno-opt/dyno-ir/xilinx/memories.dyno"': f'"{memories}"',
        'meta.SELECT_MODULES_PASS map("regex": "Top")': f'meta.SELECT_MODULES_PASS op.map("regex": "{spec.top_regex}")',
        'DUMP_SIM_HEADER_PASS map("path": "sim_header.h")': f'meta.DUMP_SIM_HEADER_PASS op.map("path": "{Path(spec.work) / spec.header}")',
        'DUMP_PASS map("path": "design2.dyno")': f'meta.DUMP_PASS op.map("path": "{Path(spec.work) / spec.design}")',
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    return write_script(Path(spec.work) / "gl_flow.dyno", text.splitlines())


def dyno_script(script, work, timeout, log=None, label="GL checkpoint/harness"):
    result = run(
        [DYNO_SV, "script", str(script), str(FLOW)],
        log or Path(work) / "script.log",
        work,
        timeout,
    )
    phase(label, result)
    return result


def build_testbench(build):
    cxx = os.environ.get("CXX", "clang++")
    cxxflags = shlex.split(os.environ.get("CXXFLAGS", ""))
    ldflags = shlex.split(os.environ.get("LDFLAGS", ""))
    includes = [
        build.include_dir,
        TEST_DIR,
        DYNO_ROOT / "include",
        DYNO_ROOT / "tools/dyno-sim/include",
        DYNO_ROOT / "tools/dyno-sim/libfst/src",
    ]
    libraries = [
        DYNO_BUILD / "lib/libcore.a",
        DYNO_BUILD / "lib/libhw.a",
        DYNO_BUILD / "lib/libcoreSupport.a",
        DYNO_BUILD / "tools/dyno-sim/libfst.a",
    ]
    args = [
        cxx,
        "-std=c++23",
        "-O2",
        "-fno-rtti",
        *cxxflags,
        *[f"-I{path}" for path in includes],
        str(build.harness),
        *[str(path) for path in libraries],
        *ldflags,
        "-lz",
        "-lpthread",
        "-o",
        str(build.out),
    ]
    result = run(args, build.log, build.work, build.timeout)
    phase(build.label, result)
    return result


def dyno_synth(spec):
    cmd = [DYNO_SV, "synth"]
    if spec.top:
        cmd.append("--top=" + str(spec.top))
    cmd.extend(["-s=" + str(FLOW), "-s=" + str(spec.flow)])
    cmd.extend(str(file) for file in spec.files)
    if spec.out:
        cmd.append("-o=" + str(spec.out))
    cmd.extend("--Xslang=" + flag for flag in SLANG)
    return run(cmd, spec.log, spec.work, spec.timeout)


def rtl_synth(spec):
    flow = make_rtl_flow(spec)
    result = dyno_synth(
        SynthSpec(
            flow,
            spec.files,
            None,
            spec.work,
            spec.timeout,
            spec.top_regex,
            Path(spec.work) / "rtl_synth.log",
        )
    )
    phase(spec.label, result)
    return result


def gl_synth(spec):
    flow = make_gl_synth_flow(spec.tech, spec.work, spec.top_regex)
    out = Path(spec.work) / f"{spec.tech}.v"
    result = dyno_synth(
        SynthSpec(
            flow,
            spec.files,
            out,
            spec.work,
            spec.timeout,
            spec.top_regex,
            Path(spec.work) / f"gl_synth_{spec.tech}.log",
        )
    )
    cells = parse_cells(out, spec.tech)
    synth = SynthResult(
        result.status,
        spec.tech,
        str(out),
        cells,
        sum(cells.values()),
        result.elapsed_s,
        result.log,
        result.error,
    )
    phase(
        f"synth {spec.tech}",
        result,
        f"{synth.cell_count} cells" if synth.status == PASSED else None,
    )
    return Result(synth.status, synth.elapsed_s, synth.log, synth.error, data=synth)


def first_failure(results, deps):
    for dependency in deps:
        result = results.get(dependency)
        if result is None:
            return Result(FAILED, error=f"missing dependency: {dependency}")
        if not result.passed:
            return result
    return None


def failed_job(name, dependency=None):
    elapsed = dependency.elapsed_s if dependency else 0.0
    log = dependency.log if dependency else None
    error = (dependency.error if dependency else None) or "dependency failed"
    returncode = (
        dependency.returncode if dependency and dependency.returncode is not None else 1
    )
    job = JobResult(name, 0, FAILED, returncode, log or "", elapsed)
    job.error = error
    return Result(FAILED, elapsed, log, error, returncode, job)


def program_command(program, spec, index, total):
    limit = program.cycles or spec.default_cycles
    if spec.cycle_cap is not None:
        limit = min(limit, spec.cycle_cap)
    args = [
        spec.binary,
        spec.dyno,
        str(limit),
        spec.top,
        program.bin,
        str(program.mmio),
        str(program.halt),
    ]
    return Command(
        program.name,
        args,
        program,
        limit,
        spec.summary_prefix,
        getattr(program, spec.partial_field),
        spec.work,
        spec.timeout,
        spec.log_prefix,
        spec.progress_prefix,
        index,
        total,
    )


def execute_command(command):
    work = Path(command.work)
    log = work / f"{command.log_prefix}_{command.name}.log"
    job_work = work / f"{command.log_prefix}_{command.name}"
    if job_work.exists():
        shutil.rmtree(job_work)
    job_work.mkdir(parents=True)
    result = run(command.args, log, job_work, command.timeout)
    text = log.read_text(errors="replace") if log.exists() else ""
    job = JobResult(
        command.name,
        command.index or 0,
        result.status,
        result.returncode or 0,
        str(log),
        result.elapsed_s,
    )
    job.instret = None
    if command.program:
        summary = (
            next(
                (
                    line.strip()
                    for line in text.splitlines()
                    if line.startswith(command.summary_prefix)
                ),
                None,
            )
            if command.summary_prefix
            else None
        )
        output = text.split("OUTPUT: ", 1)[1].strip() if "OUTPUT: " in text else ""
        if summary is None or "failed=true" in summary:
            status = FAILED
        elif "partial=true" in summary:
            status = PARTIAL if command.allow_partial else FAILED
        else:
            status = PASSED
        job.status = status
        job.summary = summary
        job.output = output
        job.cycles = command.cycles
        job.benchmark = command.program.benchmark
        job.allow_partial = command.allow_partial
    else:
        mismatch_lines = text.count("mismatch")
        match = re.search(r"instret:\s+(\d+)", text)
        instret = int(match.group(1)) if match else None
        passed = (
            result.passed
            and mismatch_lines == 0
            and (
                ("PASSED" in text and "FAILED" not in text)
                if ("PASSED" in text or "FAILED" in text)
                else instret is not None and instret > 0
            )
        )
        job.status = PASSED if passed else FAILED
        job.mismatch_lines = mismatch_lines
        job.instret = instret
    job.error = result.error
    if command.progress_prefix:
        index = (
            f": {command.index}/{command.total}" if command.index is not None else ""
        )
        instret = f", instret={job.instret}" if job.instret is not None else ""
        progress(
            f"{command.progress_prefix}{index} {job.name}: {status_text(job.status)}{instret}, {job.elapsed_s:.1f}s"
        )
    return Result(job.status, job.elapsed_s, job.log, job.error, job.returncode, job)


def command_task(command, deps):
    def task(results):
        failure = first_failure(results, deps)
        return (
            failed_job(command.name, failure) if failure else execute_command(command)
        )

    return task


def program_run_task(run):
    def task(results):
        failure = first_failure(results, (run.build_name, run.tb_name))
        if failure:
            return failed_job(run.program.name, failure)
        built = results[run.build_name].data
        if built is None:
            return failed_job(
                run.program.name, Result(FAILED, error="missing built program")
            )
        return execute_command(program_command(built, run.spec, run.index, run.total))

    return task


def tb_task(build):
    def task(results):
        failure = first_failure(results, build.deps)
        return failure if failure else build_testbench(build)

    return task


def checkpoint_task(build):
    def task(results):
        failure = first_failure(results, build.deps)
        if failure:
            return failure
        checkpoint = Path(build.checkpoint)
        if not DRY_RUN and not checkpoint.exists():
            return Result(FAILED, error=f"missing checkpoint: {checkpoint}")
        flow = make_gl_sim_flow(
            GlFlow(build.tech, checkpoint, build.work, build.top_regex)
        )
        return dyno_script(
            flow,
            build.work,
            build.timeout,
            Path(build.work) / "gl_synth.log",
            "GL checkpoint/harness",
        )

    return task


def aggregate_programs(programs, phase_name=None):
    if not programs:
        return SimResult(FAILED, [], None, 0, phase_name, "no commands")
    mismatch_lines = sum(program.mismatch_lines for program in programs)
    passed_count = sum(program.status == PASSED for program in programs)
    status = (
        PASSED
        if all(program.status in (PASSED, PARTIAL) for program in programs)
        else FAILED
    )
    summary = programs[-1].summary or f"{passed_count}/{len(programs)} programs passed"
    return SimResult(status, programs, summary, mismatch_lines, phase_name)


def compare_sims(rtl, gl):
    if not rtl.programs or not gl.programs:
        return Comparison(FAILED, [])
    rtl_by_name = {program.name: program for program in rtl.programs}
    mismatches = []
    for program in gl.programs:
        rtl_program = rtl_by_name.get(program.name)
        if rtl_program is None:
            mismatches.append(Mismatch(program.name, "missing rtl"))
        elif program.status == PARTIAL:
            if not program.allow_partial:
                mismatches.append(Mismatch(program.name, PARTIAL))
        elif rtl_program.status != PASSED or program.status != PASSED:
            mismatches.append(Mismatch(program.name, "status"))
        elif rtl_program.output != program.output:
            mismatches.append(Mismatch(program.name))
    return Comparison(PASSED if not mismatches else FAILED, mismatches)


def target_status(target):
    if any(synth.status != PASSED for synth in target.synth.values()):
        return FAILED
    if target.sim.status not in (PASSED, PARTIAL):
        return FAILED
    if target.gl_sim and target.gl_sim.status not in (PASSED, PARTIAL):
        return FAILED
    if target.comparison and target.comparison.status != PASSED:
        return FAILED
    return PASSED


def failed_target(name, error):
    sim = SimResult(FAILED, [], None, 0, None, str(error) if error else "target failed")
    target = TargetResult(name, {}, sim, None, None, FAILED)
    return Result(FAILED, data=target)


def generic_target_tasks(target, args):
    work = DYNO_WORK / target.name
    work.mkdir(parents=True, exist_ok=True)
    graph = TaskGraph(target.name)
    build_names = {
        program.name: graph.add(
            f"build:{program.name}",
            lambda results, program=program: target.build_program(
                program, work, args.sim_timeout
            ),
            priority=PRIO_COREMARK if program.benchmark else PRIO_BUILD,
        )
        for program in target.programs
    }
    synth_names = {}
    for tech in args.techs:
        tech_work = work / "synth" / tech
        tech_work.mkdir(parents=True, exist_ok=True)
        synth_names[tech] = graph.add(
            f"synth:{tech}",
            lambda results, tech=tech, tech_work=tech_work: gl_synth(
                GlSynth(tech, target.files, tech_work, args.synth_timeout, target.top)
            ),
            priority=PRIO_SYNTH,
        )
    primary_tech = args.techs[0] if args.techs else "xilinx"

    def add_tb(suffix, deps, include_dir, timeout, log, label):
        return graph.add(
            suffix,
            tb_task(
                TbBuild(
                    deps,
                    target.harness,
                    include_dir,
                    include_dir / "tb",
                    include_dir,
                    timeout,
                    log,
                    label,
                )
            ),
            deps=deps,
            priority=PRIO_TB,
        )

    rtl_synth_name = graph.add(
        "rtl_synth",
        lambda results: rtl_synth(
            RtlSynth(target.files, work, target.sim_top, args.sim_timeout)
        ),
        priority=PRIO_SYNTH,
    )
    rtl_tb_name = add_tb(
        "rtl_tb",
        (rtl_synth_name,),
        work,
        args.sim_timeout,
        work / "sim_build.log",
        "sim build",
    )
    gl_work = work / "gl"
    gl_work.mkdir(parents=True, exist_ok=True)

    def add_checkpoint(deps, checkpoint, timeout):
        return graph.add(
            "gl_checkpoint",
            checkpoint_task(
                CheckpointBuild(
                    deps, primary_tech, checkpoint, gl_work, target.sim_top, timeout
                )
            ),
            deps=deps,
            priority=PRIO_SYNTH,
        )

    checkpoint_name = add_checkpoint(
        (synth_names[primary_tech],),
        work / "synth" / primary_tech / "post_techmap.dyno",
        args.gl_timeout,
    )
    gl_tb_name = add_tb(
        "gl_tb",
        (checkpoint_name,),
        gl_work,
        args.gl_timeout,
        gl_work / "gl_build.log",
        "gl build",
    )

    def add_runs(programs, tb_name, spec, prefix):
        return [
            graph.add(
                f"{prefix}:{program.name}",
                program_run_task(
                    ProgramRun(
                        program,
                        build_names[program.name],
                        tb_name,
                        spec,
                        index,
                        len(programs),
                    )
                ),
                deps=(build_names[program.name], tb_name),
                priority=PRIO_COREMARK if program.benchmark else PRIO_PROGRAM,
            )
            for index, program in enumerate(programs, 1)
        ]

    sim_spec = RunSpec(
        work / "tb",
        work / "design.dyno",
        target.sim_top,
        work,
        args.sim_timeout,
        "sim",
        default_cycles=args.sim_cycles,
        summary_prefix=target.summary_prefix,
    )
    sim_names = add_runs(target.programs, rtl_tb_name, sim_spec, "sim")
    gl_programs = (
        target.gl_programs if target.gl_programs is not None else target.programs
    )
    gl_spec = RunSpec(
        gl_work / "tb",
        gl_work / "design2.dyno",
        target.sim_top,
        gl_work,
        args.gl_timeout,
        "gl",
        "gl programs",
        args.gl_cycles,
        args.gl_cycles,
        target.summary_prefix,
        "allow_partial_gl",
    )
    gl_names = add_runs(gl_programs, gl_tb_name, gl_spec, "gl_sim")

    def final_task(results):
        sim = aggregate_programs(program_jobs(results, sim_names), "sim_run")
        gl_sim = aggregate_programs(program_jobs(results, gl_names), "gl_sim")
        synth = {
            tech: results[name].data
            for tech, name in synth_names.items()
            if name in results
        }
        comparison = compare_sims(sim, gl_sim)
        result = TargetResult(target.name, synth, sim, gl_sim, comparison, PASSED)
        result.status = target_status(result)
        for programs in (sim.programs, gl_sim.programs):
            for program in programs:
                program.output = None
        return Result(result.status, data=result)

    graph.add(
        "target",
        final_task,
        deps=tuple(list(synth_names.values()) + sim_names + gl_names),
        priority=PRIO_FINAL,
    )
    return graph.tasks

import os
import shutil
import time
from pathlib import Path

import infra
from programs import RISCV_TESTS

NAME = "soomrv"
HERE = Path(__file__).resolve().parent
REPO = HERE / "SoomRV"
CATEGORIES = ["rv32mi", "rv32si", "rv32ua", "rv32uc"]
EXCLUDE = {"rv32mi-p-instret_overflow", "rv32mi-p-pmpaddr"}
TOP = "SoC"
AS_FLAGS = ["-mabi=ilp32", "-march=rv32imac_zicsr_zfinx_zba_zbb_zbs_zicbom_zifencei"]
EXCLUDE_SOURCES = {
    "src/Top.sv",
    "src/ExternalAXISim.sv",
    "src/ExternalBus.sv",
    "src/ExternalBusMem.sv",
    "src/FPU.sv",
    "src/FMul.sv",
    "src/FDiv.sv",
    "src/MemRTL2W.sv",
}


def source_files():
    text = (REPO / "Makefile").read_text()
    files = []
    for line in text[text.index("SRC_FILES =") :].splitlines()[1:]:
        line = line.strip()
        if not line:
            break
        line = line[:-1].strip() if line.endswith("\\") else line
        if line.endswith(".sv") and line not in EXCLUDE_SOURCES:
            files.append(str(REPO / line))
    return files


def golden_sources():
    return source_files() + [
        str(REPO / "src/Top.sv"),
        str(REPO / "src/ExternalAXISim.sv"),
    ]


def riscv_test_targets():
    targets = []
    for category in CATEGORIES:
        for source in sorted((RISCV_TESTS / "isa" / category).glob("*.S")):
            target = f"{category}-p-{source.stem}"
            if target not in EXCLUDE:
                targets.append(target)
    return targets


def run_step(cmd, log, cwd, timeout):
    result = infra.run(cmd, log, cwd, timeout)
    return None if result.passed else result


def build_riscv_isa_sim(work, timeout, jobs):
    repo = REPO / "riscv-isa-sim"
    if all(
        (repo / lib).exists() for lib in ("libriscv.a", "libsoftfloat.a", "libdisasm.a")
    ):
        return infra.Result()
    start = time.monotonic()
    base = "-Os -g0"
    cxxflags = f"{base} {os.environ.get('CXXFLAGS', '')}".strip()
    cxx = os.environ.get("CXX", "clang++")
    configure = [
        "./configure",
        f"CFLAGS={base}",
        f"CXXFLAGS={cxxflags}",
        f"CXX={cxx}",
        "LDFLAGS=",
        "--with-boost=no",
        "--with-boost-asio=no",
        "--with-boost-regex=no",
    ]
    error = run_step(configure, work / "riscv_configure.log", repo, timeout)
    if error:
        infra.progress(
            f"riscv-isa-sim build: {time.monotonic() - start:.1f}s, {infra.status_text('failed')}"
        )
        return error
    error = run_step(
        f"make -j {jobs} libriscv.a libsoftfloat.a libdisasm.a",
        work / "riscv_build.log",
        repo,
        timeout,
    )
    if error:
        infra.progress(
            f"riscv-isa-sim build: {time.monotonic() - start:.1f}s, {infra.status_text('failed')}"
        )
        return error
    infra.progress(f"riscv-isa-sim build: {time.monotonic() - start:.1f}s")
    return infra.Result()


def compile_cosim(work, timeout, jobs):
    build_dir = work / "build"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    start = time.monotonic()
    cxx = os.environ.get("CXX", "clang++")
    configure = [
        "cmake",
        "-S",
        str(HERE),
        "-B",
        str(build_dir),
        f"-DCMAKE_CXX_COMPILER={cxx}",
        f"-DCMAKE_CXX_FLAGS={os.environ.get('CXXFLAGS', '')}",
        f"-DCMAKE_EXE_LINKER_FLAGS={os.environ.get('LDFLAGS', '')}",
        "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
        f"-DSOOMRV_HEADERS_DIR={work}",
        f"-DDYNO_ROOT={infra.DYNO_ROOT}",
        f"-DDYNO_BUILD={infra.DYNO_BUILD}",
        f"-DRISCV_PREFIX={infra.RISCV_PREFIX}",
    ]
    error = run_step(configure, work / "cosim_cmake.log", work, timeout)
    if error:
        infra.progress(
            f"cosim build: {time.monotonic() - start:.1f}s, {infra.status_text('failed')}"
        )
        return error
    error = run_step(
        f"cmake --build {build_dir} -j {jobs}", work / "cosim_build.log", work, timeout
    )
    if error:
        infra.progress(
            f"cosim build: {time.monotonic() - start:.1f}s, {infra.status_text('failed')}"
        )
        return error
    infra.progress(f"cosim build: {time.monotonic() - start:.1f}s")
    return infra.Result(data=build_dir / "soomrv_cosim")


def build_riscv_tests(work, timeout, jobs):
    targets = riscv_test_targets()
    if not targets:
        return infra.Result(status=infra.FAILED, error="no riscv tests")
    repo = work / "riscv-tests"
    if repo.exists():
        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    shutil.copytree(
        RISCV_TESTS / "isa",
        repo / "isa",
        symlinks=True,
        ignore=shutil.ignore_patterns(".git"),
    )
    shutil.copytree(
        RISCV_TESTS / "env",
        repo / "env",
        symlinks=True,
        ignore=shutil.ignore_patterns(".git"),
    )
    start = time.monotonic()
    make_args = [
        "make",
        "-C",
        "isa",
        "XLEN=32",
        f"RISCV_PREFIX={infra.RISCV_PREFIX}",
        f"RISCV_GCC={infra.RISCV_GCC}",
        "-j",
        str(jobs),
        *targets,
    ]
    error = run_step(make_args, work / "riscv_tests_build.log", repo, timeout)
    if error:
        infra.progress(
            f"riscv-tests build: {time.monotonic() - start:.1f}s, {infra.status_text('failed')}"
        )
        return error
    infra.progress(
        f"riscv-tests build: {len(targets)} tests, {time.monotonic() - start:.1f}s"
    )
    return infra.Result(data=repo / "isa")


def build_soomrv_program(work, timeout):
    entry = work / "entry.o"
    program = work / "virtual_mem.o"
    elf = work / "virtual_mem.elf"
    for source, obj, log in (
        (REPO / "test_programs/entry.s", entry, work / "virtual_mem_entry_as.log"),
        (REPO / "test_programs/virtual_mem.s", program, work / "virtual_mem_as.log"),
    ):
        error = run_step(
            [infra.RISCV_AS, *AS_FLAGS, "-o", str(obj), str(source)],
            log,
            work,
            timeout,
        )
        if error:
            return error
    link_args = [
        *infra.RISCV_LD,
        "--no-warn-rwx-segments",
        "-T",
        str(REPO / "linker.ld"),
        str(entry),
        str(program),
        "-o",
        str(elf),
    ]
    error = run_step(link_args, work / "virtual_mem_ld.log", work, timeout)
    return error if error else infra.Result(data=elf)


def build_harness(work, timeout):
    checkpoint = work / "synth" / "xilinx" / "post_lower_cfg.dyno"
    if not infra.DRY_RUN and not checkpoint.exists():
        return infra.Result(
            status=infra.FAILED, error=f"missing checkpoint: {checkpoint}"
        )
    prefix = (
        (HERE / "script_sim_harness.dyno")
        .read_text()
        .replace('"sv/soomrv/', f'"{REPO}/src/')
    )
    flow = infra.make_gl_sim_flow(infra.GlFlow("xilinx", checkpoint, work, "Top"))
    harness = work / "harness.dyno"
    harness.write_text(prefix + flow.read_text())
    result = infra.run(
        [infra.DYNO_SV, "script", str(harness), str(infra.FLOW)],
        work / "harness.log",
        work,
        timeout,
    )
    infra.phase("GL checkpoint/harness", result)
    return result


def tasks(args):
    if not REPO.exists():
        raise RuntimeError(f"missing SoomRV checkout: {REPO}")
    work = infra.DYNO_WORK / NAME
    work.mkdir(parents=True, exist_ok=True)
    graph = infra.TaskGraph(NAME)
    techs = list(args.techs)
    if "xilinx" not in techs:
        techs.append("xilinx")
    synth_names = {}
    for tech in techs:
        tech_work = work / "synth" / tech
        tech_work.mkdir(parents=True, exist_ok=True)
        synth_names[tech] = graph.add(
            f"synth:{tech}",
            lambda results, tech=tech, tech_work=tech_work: infra.gl_synth(
                infra.GlSynth(tech, source_files(), tech_work, args.synth_timeout, TOP)
            ),
            priority=infra.PRIO_SYNTH,
        )
    golden_name = graph.add(
        "golden",
        lambda results: infra.rtl_synth(
            infra.RtlSynth(
                golden_sources(),
                work,
                None,
                args.cosim_timeout,
                "sim_header_golden.h",
                "design.dyno",
                "GTop",
                "RTL golden elaboration",
            )
        ),
        priority=infra.PRIO_SYNTH,
    )

    def checkpoint_task(results):
        failure = infra.first_failure(results, (synth_names["xilinx"],))
        return failure if failure else build_harness(work, args.cosim_timeout)

    checkpoint_name = graph.add(
        "checkpoint",
        checkpoint_task,
        deps=(synth_names["xilinx"],),
        priority=infra.PRIO_SYNTH,
    )
    isa_name = graph.add(
        "riscv_isa_sim",
        lambda results: build_riscv_isa_sim(work, args.cosim_timeout, args.workers),
        priority=infra.PRIO_SYNTH,
    )
    tests_name = graph.add(
        "riscv_tests",
        lambda results: build_riscv_tests(work, args.cosim_timeout, args.workers),
        priority=infra.PRIO_BUILD,
    )
    virtual_name = graph.add(
        "virtual_mem",
        lambda results: build_soomrv_program(work, args.cosim_timeout),
        priority=infra.PRIO_BUILD,
    )

    def cosim_task(results):
        failure = infra.first_failure(results, (golden_name, checkpoint_name, isa_name))
        return (
            failure
            if failure
            else compile_cosim(work, args.cosim_timeout, args.workers)
        )

    cosim_name = graph.add(
        "cosim",
        cosim_task,
        deps=(golden_name, checkpoint_name, isa_name),
        priority=infra.PRIO_TB,
    )
    binary = work / "build" / "soomrv_cosim"
    isa_dir = work / "riscv-tests" / "isa"
    tests = riscv_test_targets()
    total = len(tests) + 1
    test_names = []
    for index, target in enumerate(tests, 1):
        command = infra.Command(
            target,
            [
                str(binary),
                "-i",
                str(work / "design.dyno"),
                "-m",
                str(work / "design2.dyno"),
                "-c",
                str(args.cosim_cycles),
                "-q",
                "-t",
                str(isa_dir / target),
            ],
            work=work,
            timeout=args.cosim_timeout,
            log_prefix="test",
            progress_prefix="sim programs",
            index=index,
            total=total,
        )
        test_names.append(
            graph.add(
                f"test:{target}",
                infra.command_task(command, (cosim_name, tests_name)),
                deps=(cosim_name, tests_name),
                priority=infra.PRIO_PROGRAM,
            )
        )
    command = infra.Command(
        "virtual_mem",
        [
            str(binary),
            "-i",
            str(work / "design.dyno"),
            "-m",
            str(work / "design2.dyno"),
            "-c",
            str(args.cosim_cycles),
            "-q",
            str(work / "virtual_mem.elf"),
        ],
        work=work,
        timeout=args.cosim_timeout,
        log_prefix="test",
        progress_prefix="sim programs",
        index=total,
        total=total,
    )
    test_names.append(
        graph.add(
            "test:virtual_mem",
            infra.command_task(command, (cosim_name, virtual_name)),
            deps=(cosim_name, virtual_name),
            priority=infra.PRIO_PROGRAM,
        )
    )

    def final_task(results):
        sim = infra.aggregate_programs(
            infra.program_jobs(results, test_names), "sim_run"
        )
        synth = {
            tech: results[name].data
            for tech, name in synth_names.items()
            if name in results
        }
        target = infra.TargetResult(NAME, synth, sim, None, None, infra.PASSED)
        target.status = infra.target_status(target)
        return infra.Result(status=target.status, data=target)

    graph.add(
        "target",
        final_task,
        deps=tuple(list(synth_names.values()) + test_names),
        priority=infra.PRIO_FINAL,
    )
    return graph.tasks

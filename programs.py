from dataclasses import dataclass, field
from pathlib import Path

import infra

AS_FLAGS = ["-mabi=ilp32"]
CC_FLAGS = ["-mabi=ilp32", "-nostdlib", "-ffreestanding", "-O2", "-include", "stddef.h"]
RISCV_TESTS = infra.PROGRAMS_DIR / "riscv-tests"
RISCV_ISA = RISCV_TESTS / "isa"
RISCV_MACROS = RISCV_ISA / "macros" / "scalar"
RISCV_TEST_HEADER_DIR = infra.PROGRAMS_DIR


@dataclass
class Program:
    name: str
    sources: list[Path]
    entry: str = "0"
    linker: Path | None = None
    include: list[Path] = field(default_factory=list)
    defines: list[str] = field(default_factory=list)
    arch: str = "rv32i"
    mmio: int = infra.MMIO_BASE
    halt: int = infra.HALT_ADDR
    cycles: int | None = None
    benchmark: bool = False
    allow_partial: bool = False
    allow_partial_gl: bool = False


@dataclass
class TestSpec:
    categories: list[str]
    exclude: list[str]
    arch: str
    extra_sources: list[Path] | None = None
    linker: Path | None = None
    entry: str = "mytest"
    include: list[Path] | None = None
    mmio: int = infra.MMIO_BASE
    halt: int = infra.HALT_ADDR
    header_dir: Path = RISCV_TEST_HEADER_DIR
    cycles: int = 1_000_000


def build(program, work, timeout):
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    defines = [f"-D{define}" for define in program.defines]
    includes = [f"-I{path}" for path in program.include]
    objects = []
    for source in map(Path, program.sources):
        obj = work / f"{program.name}_{source.stem}.o"
        if source.suffix in (".c", ".cc", ".cpp"):
            command = [
                "riscv32-elf-gcc",
                *CC_FLAGS,
                f"-march={program.arch}",
                *defines,
                *includes,
                "-c",
                str(source),
                "-o",
                str(obj),
            ]
        elif source.suffix == ".S":
            command = [
                "riscv32-elf-gcc",
                "-x",
                "assembler-with-cpp",
                f"-march={program.arch}",
                *AS_FLAGS,
                *defines,
                *includes,
                "-c",
                str(source),
                "-o",
                str(obj),
            ]
        else:
            command = [
                "riscv32-elf-as",
                f"-march={program.arch}",
                *AS_FLAGS,
                *includes,
                "-o",
                str(obj),
                str(source),
            ]
        result = infra.run(
            command, work / f"{program.name}_{source.stem}_as.log", work, timeout
        )
        if not result.passed:
            return result
        objects.append(obj)
    elf = work / f"{program.name}.elf"
    libgcc_log = work / f"{program.name}_libgcc.log"
    result = infra.run(
        [
            "riscv32-elf-gcc",
            f"-march={program.arch}",
            "-mabi=ilp32",
            "-print-libgcc-file-name",
        ],
        libgcc_log,
        work,
        timeout,
    )
    if not result.passed:
        return result
    libgcc = libgcc_log.read_text().strip() if libgcc_log.exists() else "<libgcc>"
    linker = ["-T", str(program.linker)] if program.linker else ["-Ttext=0"]
    result = infra.run(
        [
            "riscv32-elf-ld",
            "--no-relax",
            *linker,
            "-e",
            program.entry,
            *objects,
            libgcc,
            "-o",
            str(elf),
        ],
        work / f"{program.name}_ld.log",
        work,
        timeout,
    )
    if not result.passed:
        return result
    binary = work / f"{program.name}.bin"
    result = infra.run(
        ["riscv32-elf-objcopy", "-O", "binary", str(elf), str(binary)],
        work / f"{program.name}_objcopy.log",
        work,
        timeout,
    )
    if not result.passed:
        return result
    return infra.Result(
        data=infra.BuiltProgram(
            program.name,
            str(binary),
            str(elf),
            program.mmio,
            program.halt,
            program.cycles,
            program.benchmark,
            program.allow_partial,
            program.allow_partial_gl,
        )
    )


def riscv_test_programs(spec):
    programs = []
    exclude = set(spec.exclude)
    for category in spec.categories:
        for source in sorted((RISCV_ISA / category).glob("*.S")):
            test = source.stem
            if test in exclude:
                continue
            sources = [source] + (spec.extra_sources or [])
            programs.append(
                Program(
                    f"{category}-{test}",
                    sources,
                    entry=spec.entry,
                    linker=spec.linker,
                    include=[spec.header_dir, RISCV_MACROS, *(spec.include or [])],
                    defines=[
                        "TEST_FUNC_NAME=mytest",
                        f'TEST_FUNC_TXT="{test}"',
                        "TEST_FUNC_RET=mytest_ret",
                        f"MMIO_BASE={spec.mmio}",
                        f"HALT_ADDR={spec.halt}",
                    ],
                    arch=spec.arch,
                    mmio=spec.mmio,
                    halt=spec.halt,
                    cycles=spec.cycles,
                )
            )
    return programs


def coremark(
    arch, cycles, allow_partial=False, mmio=infra.MMIO_BASE, halt=infra.HALT_ADDR
):
    root = infra.PROGRAMS_DIR / "coremark"
    repo = root / "coremark"
    sources = [
        root / "crt0.S",
        root / "coremark_port.c",
        root / "ee_printf.c",
        repo / "core_list_join.c",
        repo / "core_main.c",
        repo / "core_matrix.c",
        repo / "core_state.c",
        repo / "core_util.c",
    ]
    return Program(
        "coremark",
        sources,
        entry="_start",
        linker=root / "link.ld",
        include=[repo, repo / "barebones"],
        defines=[
            "ITERATIONS=1",
            "HAS_FLOAT=0",
            'FLAGS_STR="-O2"',
            f"MMIO_BASE={mmio}",
            f"HALT_ADDR={halt}",
        ],
        benchmark=True,
        allow_partial=allow_partial,
        allow_partial_gl=True,
        arch=arch,
        cycles=cycles,
        mmio=mmio,
        halt=halt,
    )

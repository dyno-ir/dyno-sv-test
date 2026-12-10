from pathlib import Path

import infra
from programs import TestSpec, build, coremark, riscv_test_programs

NAME = "serv"
HERE = Path(__file__).resolve().parent
REPO = HERE / "serv"
TB = HERE / "tb.cpp"
TOP = "serv_rf_top"
SIM_TOP = "serv_rf_top"
CATEGORIES = ["rv32ui"]
EXCLUDE = ["ma_data", "fence_i"]
GL_EXCLUDE = ["rv32ui-ld_st"]
PROGRAMS = riscv_test_programs(
    TestSpec(
        CATEGORIES, EXCLUDE, "rv32i", extra_sources=[infra.PROGRAMS_DIR / "exit.S"]
    )
)
PROGRAMS.append(coremark("rv32i", 10_000_000, allow_partial=True))


def source_files():
    return [str(path) for path in sorted((REPO / "rtl").glob("*.v"))]


def tasks(args):
    if not REPO.exists():
        raise RuntimeError(f"missing serv checkout: {REPO}")
    gl_programs = [program for program in PROGRAMS if program.name not in GL_EXCLUDE]
    return infra.generic_target_tasks(
        infra.GenericTarget(
            NAME,
            source_files(),
            TOP,
            SIM_TOP,
            TB,
            "SERV ",
            PROGRAMS,
            gl_programs,
            build,
        ),
        args,
    )

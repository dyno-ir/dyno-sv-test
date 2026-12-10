import subprocess
from pathlib import Path

import infra
from programs import TestSpec, build, coremark, riscv_test_programs

NAME = "picorv32"
HERE = Path(__file__).resolve().parent
REPO = HERE / "picorv32"
PATCH = HERE / "patch"
TB = HERE / "tb.cpp"
TOP = "picorv32"
SIM_TOP = "picorv32"
CATEGORIES = ["rv32ui"]
EXCLUDE = ["ma_data", "fence_i"]
PROGRAMS = riscv_test_programs(
    TestSpec(
        CATEGORIES, EXCLUDE, "rv32i", extra_sources=[infra.PROGRAMS_DIR / "exit.S"]
    )
)
PROGRAMS.append(coremark("rv32i", 10_000_000))


def apply_patch():
    if not REPO.exists():
        raise RuntimeError(f"missing picorv32 checkout: {REPO}")
    if infra.DRY_RUN:
        infra.run(
            ["git", "-C", str(REPO), "apply", str(PATCH)], REPO / "patch.log", REPO, 60
        )
        return
    if (
        subprocess.run(
            ["git", "-C", str(REPO), "apply", "--reverse", "--check", str(PATCH)],
            capture_output=True,
        ).returncode
        == 0
    ):
        return
    check = subprocess.run(
        ["git", "-C", str(REPO), "apply", "--check", str(PATCH)], capture_output=True
    )
    if check.returncode:
        raise RuntimeError(check.stderr.decode(errors="replace").strip())
    subprocess.run(["git", "-C", str(REPO), "apply", str(PATCH)], check=True)


def tasks(args):
    apply_patch()
    return infra.generic_target_tasks(
        infra.GenericTarget(
            NAME,
            [str(REPO / "picorv32.v")],
            TOP,
            SIM_TOP,
            TB,
            "PICORV32 ",
            PROGRAMS,
            None,
            build,
        ),
        args,
    )

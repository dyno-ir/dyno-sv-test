cmake_minimum_required(VERSION 3.13)

project(dyno_sv_test LANGUAGES CXX)

enable_testing()

set(DYNO_SV_TEST_DIR "${CMAKE_CURRENT_SOURCE_DIR}")

set(DYNO_SV_TARGETS "")
function(dyno_sv_check_target target)
    if(NOT EXISTS "${DYNO_SV_TEST_DIR}/designs/${target}/run.py")
        return()
    endif()
    foreach(repo ${ARGN})
        if(NOT EXISTS "${DYNO_SV_TEST_DIR}/designs/${target}/${repo}/.git")
            message(FATAL_ERROR "missing ${target}/${repo} checkout")
        endif()
    endforeach()
    if(DYNO_SV_TARGETS)
        set(DYNO_SV_TARGETS "${DYNO_SV_TARGETS};${target}" PARENT_SCOPE)
    else()
        set(DYNO_SV_TARGETS "${target}" PARENT_SCOPE)
    endif()
endfunction()

dyno_sv_check_target(picorv32 picorv32)
dyno_sv_check_target(cv32e40p cv32e40p)
dyno_sv_check_target(serv serv)
dyno_sv_check_target(soomrv SoomRV SoomRV/riscv-isa-sim)

if(NOT DYNO_SV_TARGETS)
    return()
endif()

find_program(DYNO_ABC_PATH NAMES yosys-abc abc)

add_test(
    NAME dyno_sv_test
    COMMAND ${CMAKE_COMMAND} -E env
        "CXX=${CMAKE_CXX_COMPILER}"
        "CXXFLAGS=${CMAKE_CXX_FLAGS}"
        "LDFLAGS=${CMAKE_EXE_LINKER_FLAGS}"
        "DYNO_ROOT=${DYNO_SV_TEST_DIR}/../.."
        "DYNO_BUILD=${CMAKE_BINARY_DIR}"
        "DYNO_ABC_PATH=${DYNO_ABC_PATH}"
        python3 "${DYNO_SV_TEST_DIR}/driver.py"
        --targets ${DYNO_SV_TARGETS}
        --out "${CMAKE_BINARY_DIR}/bench_all.json"
)
set_tests_properties(dyno_sv_test PROPERTIES
    WORKING_DIRECTORY "${CMAKE_SOURCE_DIR}"
    TIMEOUT 10800
    RUN_SERIAL TRUE
)

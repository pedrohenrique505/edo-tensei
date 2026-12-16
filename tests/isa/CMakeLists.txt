cmake_minimum_required(VERSION 3.21)
project(IsaFuzz LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_BUILD_TYPE Release)
add_compile_options(-march=x86-64-v3 -fno-strict-aliasing -ffp-contract=off)

get_filename_component(REPO_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../.." ABSOLUTE)
set(RECOMP "${REPO_ROOT}/external/PS2Recomp")
set(DEPS "${RECOMP}/out/build/_deps")

set(RABBITIZER_SRC "${DEPS}/rabbitizer-src" CACHE PATH "")
set(ELFIO_SRC "${DEPS}/elfio-src" CACHE PATH "")
set(TOML_SRC "${DEPS}/toml11-src" CACHE PATH "")
set(DWARF_INCLUDE "/usr/include/libdwarf-2" CACHE PATH "")

file(GLOB_RECURSE RABBITIZER_SOURCES
    "${RABBITIZER_SRC}/src/analysis/*.c"
    "${RABBITIZER_SRC}/src/common/*.c"
    "${RABBITIZER_SRC}/src/instructions/*.c")
add_library(rabbitizer_local STATIC ${RABBITIZER_SOURCES})
target_include_directories(rabbitizer_local PUBLIC
    "${RABBITIZER_SRC}/include" "${RABBITIZER_SRC}/tables" "${RABBITIZER_SRC}/tables/tables")

set(CODEGEN_SOURCES
    code_generator control_flow_analyzer control_flow_emitter cop0_translator fpu_translator
    function_emitter function_table_emitter gif_dma_kick_analyzer instruction_translator
    jump_table_switch_emitter mmi_translation_helpers mmi_translator r5900_decoder
    recompiler_reporter regimm_translator special_translator vu_translation_helpers vu_translator)
list(TRANSFORM CODEGEN_SOURCES PREPEND "${RECOMP}/ps2xRecomp/src/lib/")
list(TRANSFORM CODEGEN_SOURCES APPEND ".cpp")

find_package(fmt REQUIRED)

add_executable(isa_codegen isa_codegen.cpp ${CODEGEN_SOURCES})
target_include_directories(isa_codegen PRIVATE
    "${RECOMP}/ps2xRecomp/include" "${RECOMP}/ps2xRuntime/include"
    "${ELFIO_SRC}" "${TOML_SRC}" "${DWARF_INCLUDE}")
target_compile_definitions(isa_codegen PRIVATE LIBDWARF_STATIC)
target_link_libraries(isa_codegen PRIVATE rabbitizer_local fmt::fmt)

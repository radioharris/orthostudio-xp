# Live's levels and BC1 blocks (orthostudio.live.imaging): a library of its own, osxp_levels.
#
#   cmake -S native/levels -B native/levels/build && cmake --build native/levels/build --config Release
#
# No fused multiply-add and no fast-math: the sums must be numpy's, in float32, to the bit.
cmake_minimum_required(VERSION 3.13)
project(osxp_levels LANGUAGES C)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()
if(APPLE AND NOT CMAKE_OSX_ARCHITECTURES)
  set(CMAKE_OSX_ARCHITECTURES "arm64;x86_64" CACHE STRING "Universal binary" FORCE)
endif()
set(CMAKE_C_STANDARD 99)

add_library(osxp_levels SHARED levels.c)
# build/osxp_levels.dylib, .dll or .so whatever the generator, multi-configuration ones included
set_target_properties(osxp_levels PROPERTIES
  PREFIX ""
  C_VISIBILITY_PRESET hidden
  LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}"
  LIBRARY_OUTPUT_DIRECTORY_RELEASE "${CMAKE_BINARY_DIR}"
  LIBRARY_OUTPUT_DIRECTORY_DEBUG "${CMAKE_BINARY_DIR}"
  RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}"
  RUNTIME_OUTPUT_DIRECTORY_RELEASE "${CMAKE_BINARY_DIR}"
  RUNTIME_OUTPUT_DIRECTORY_DEBUG "${CMAKE_BINARY_DIR}")
if(MSVC)
  target_compile_options(osxp_levels PRIVATE /fp:precise)
else()
  target_compile_options(osxp_levels PRIVATE -fno-fast-math -ffp-contract=off)
endif()

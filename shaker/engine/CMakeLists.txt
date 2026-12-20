cmake_minimum_required(VERSION 3.15...3.30)
project(shaker_engine LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

add_library(shaker_core STATIC
  src/config.cpp
  src/dsp.cpp
  src/voices.cpp
  src/effects.cpp
  src/engine.cpp
  src/sim.cpp
)
target_include_directories(shaker_core PUBLIC src)
set_target_properties(shaker_core PROPERTIES POSITION_INDEPENDENT_CODE ON)

if (SKBUILD)
  find_package(Python 3.10 COMPONENTS Interpreter Development.Module REQUIRED)
  find_package(nanobind CONFIG REQUIRED)
  nanobind_add_module(shaker_engine python/bindings.cpp)
  target_link_libraries(shaker_engine PRIVATE shaker_core)
  install(TARGETS shaker_engine LIBRARY DESTINATION .)
endif()

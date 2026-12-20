# shaker-engine

The shaker's audio engine, for the desktop and the ESPHome component. Built
with CMake + scikit-build-core + nanobind into the `shaker_engine` module.

## Build

From the shaker directory:

```sh
pip install ./engine
```

Needs a C++17 compiler; CMake, nanobind and scikit-build-core come from pip.
Delete `engine/build/` before retrying a failed build: CMake caches the
compiler it found.

### macOS, Apple's compiler

Needs the Xcode Command Line Tools (`xcode-select --install`). If another
clang (conda, Homebrew) comes first in `PATH`, force Apple's:

```sh
CC=/usr/bin/clang CXX=/usr/bin/clang++ pip install ./engine
```

### conda

Install the compilers and build tools into the env, then reactivate it so
its activation scripts set `CC` / `CXX` and the SDK flags:

```sh
conda install -c conda-forge cxx-compiler cmake ninja nanobind scikit-build-core
conda deactivate && conda activate <env>
pip install --no-build-isolation ./engine
```

- `cxx-compiler` brings clang (macOS) or gcc (Linux) plus the C++ standard
  headers (`libcxx-devel` on macOS). A bare `clang` / `clangxx` without
  them fails with `fatal error: 'cstddef' file not found`.
- On macOS conda's clang still uses Apple's SDK: the Command Line Tools
  must be installed (`xcrun --show-sdk-path` prints a path).
- `--no-build-isolation` builds with the env's cmake / nanobind instead of
  fetching them into a temporary env.
- On Linux, if CMake reports `CMAKE_AR-NOTFOUND`, the env wasn't
  reactivated; or point CMake at conda's archiver:
  `CMAKE_ARGS="-DCMAKE_AR=$CONDA_PREFIX/bin/x86_64-conda-linux-gnu-ar -DCMAKE_RANLIB=$CONDA_PREFIX/bin/x86_64-conda-linux-gnu-ranlib"`.

Check which compiler CMake picked:

```sh
pip install -v ./engine 2>&1 | grep -i "CXX compiler"
```

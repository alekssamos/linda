# AGENTS.md

Guidance for AI coding agents working on **Linda** (NVDA ported to Linux).

## Before proposing a contribution

Read [CONTRIBUTING.md](CONTRIBUTING.md). Check current `main`, open and closed issues, pull requests and remote branches for related work. Tell the contributor about any overlap you find.

Small fixes can go straight to a PR. For larger proposals, including installers, distribution packages, updates, build and release workflows, architecture and substantial changes to shared NVDA code, check that a maintainer has agreed to the scope before implementation. Native packaging is already underway in [#232](https://github.com/getlinda/linda/issues/232). If there is no agreement yet, help the contributor describe the problem, approach and test plan in the relevant discussion.

Give the contributor a reviewable diff and an accurate record of the checks you ran, failures, skipped checks and remaining uncertainties. The contributor needs to understand and stand behind the proposed change.

## Core Rules

1. **Never log user keystrokes.**
   * Linda's own code must never log keys pressed, key names, key codes, or typed characters at any log level (including debug). NVDA's own speech debug logging is the only exception and is left as upstream has it.

2. **Formatting and linting.**
   * Follow Linda's Python style: tabs for indentation, `ruff format` and `ruff check` clean (verified by Meson's `lint` suite, line length 110 per `pyproject.toml`).

3. **Verify changes with tests.**
   * Add regression tests under `tests/linux/` or alongside the C++ component in `engine/` whenever possible.

4. **Commit and push incrementally in small, atomic commits.**
   * Do not batch multiple unrelated fixes or features into one large commit.
   * When working through a multi-item list, implement, verify (lint + relevant tests), commit, and push each logical change (with its regression tests) as its own focused commit before moving on to the next one.
   * Keep pre-existing unrelated working-tree changes out of a fix's commit (commit them separately if asked to include them).

## Repository Layout

* `source/linda.py`: Linux entry point.
* `source/linuxPlatform/`: Linux platform layer — AT-SPI client/handler/roles (`atspi/`), X11/Wayland/kernel key capture (`keys/`), Wine accessibility bridge (`wine/`), `vbufEngine.py`, `vbufLib.py`, `vbufUpdates.py`, `processes.py`, `inputHook.py`.
* `source/NVDAObjects/AtSpi/`: AT-SPI NVDAObject layer (`__init__.py`, `textInfo.py`, `compoundText.py`, `terminal.py`, `deletion.py`).
* `source/NVDAObjects/Wine/`: Wine/Proton NVDAObject layer.
* `source/virtualBuffers/atspi.py`: Browse mode `AtSpiBuffer` and `AtSpiBufferTextInfo`.
* `engine/vbufengine/`: C++ AT-SPI virtual buffer renderer and watcher (`libbre_vbuf.so`).
* `engine/mirror/` and `engine/bench/`: AT-SPI D-Bus client, tree maintenance and benchmark.
* `engine/keyd/`: kernel keyboard helper, protocol and mocked input tests.
* `engine/pwsink/`: PipeWire sink (`libpwsink.so`) and test monitor (`pwmon`).
* `engine/vbuf/`: C++ VBuf storage library (`vbufLinux.cpp`, `vbufBase/`, `common/`).
* `wine/`: Cross-compiled Wine PE bridge and NVDA Controller Client binaries.
* `linux/`: `linda-keyd` service files, desktop integration and packaging specs.
* `tests/linux/`: Sandboxed desktop, browser (Firefox/Chromium), terminal, Wine, and Wayland rig tests, plus fixtures in `tests/linux/fixtures/`.
* `tools/`: Build and packaging helpers (`build-artifacts`, `install-tree`).

## Build and Test Commands

Run desktop tests inside [the sandboxed rig](tests/linux/rig) so they do not disturb the host desktop or screen reader. See [the build guide](docs/building.md) for development shell and distribution build options.

Tests run against a Meson build directory, through `meson devenv`, which gives Linda the build's
translations, CLDR dictionaries, braille tables, documentation and native libraries. Configure it once
inside the dev shell (the options name what the dev shell provides), and recompile after changing
native code.

```bash
nix develop . -c bash -c 'meson setup build -Dcldr_data="$LINDA_NVDA_CLDR_DIR" \
  -Dlouis_tables="$LINDA_LOUIS_TABLES_DIR" -Despeak_library="$LINDA_ESPEAK_LIB" \
  -Despeak_data="$LINDA_ESPEAK_DATA_DIR" -Dicu_lib_dir="$LINDA_ICU_LIB_DIR" \
  -Dmathcat_library="$LINDA_MATHCAT_LIB" -Dmathcat_data="$LINDA_MATHCAT_DIR" \
  -Dopenevv_driver="$LINDA_OPENEVV_DRIVER_DIR" -Drig_tests=enabled'
nix develop . -c meson compile -C build
```

### Lint Checks

```bash
nix develop . -c meson test -C build --suite lint
```

### Native engine tests

Meson builds the C++20 components. Tests requiring a private bus run through the rig when
configured with `-Drig_tests=enabled`. Only use a VM to test kernel input capture.

```bash
LINDA_RIG_WM=marco nix develop . -c meson test -C build --suite engine --print-errorlogs
```

### Linux Rig Tests (X11 and Wayland)

* For X11 desktop, terminal and browser tests, set `LINDA_RIG_WM=marco`.

  ```bash
  LINDA_RIG_WM=marco nix develop . -c bash -c 'meson devenv -C build --workdir "$PWD" tests/linux/rig python3 -m pytest -q tests/linux/test_atspiObjects.py'
  ```

* After changing native code, run
  `nix develop . -c meson compile -C build` first. `meson devenv` then loads the libraries from `build/`.
* For Wayland tests, select a compositor such as sway.

  ```bash
  LINDA_RIG_COMPOSITOR=sway nix develop . -c bash -c 'meson devenv -C build --workdir "$PWD" tests/linux/rig python3 -m pytest -q tests/linux/test_waylandProxyApp.py'
  ```

* For Python 3.14, configure a second build directory with the interpreter from the `python314` dev shell. Compile it before testing.

  ```bash
  nix develop .#python314 -c bash -c 'meson setup build-py314 -Dpython="$(command -v python3)" \
    -Dcldr_data="$LINDA_NVDA_CLDR_DIR" -Dlouis_tables="$LINDA_LOUIS_TABLES_DIR" \
    -Despeak_library="$LINDA_ESPEAK_LIB" -Despeak_data="$LINDA_ESPEAK_DATA_DIR" \
    -Dmathcat_library="$LINDA_MATHCAT_LIB" -Dmathcat_data="$LINDA_MATHCAT_DIR" \
    -Dicu_lib_dir="$LINDA_ICU_LIB_DIR" -Dopenevv_driver="$LINDA_OPENEVV_DRIVER_DIR" \
    -Drig_tests=enabled'
  nix develop .#python314 -c meson compile -C build-py314
  LINDA_RIG_WM=marco nix develop .#python314 -c bash -c 'meson devenv -C build-py314 --workdir "$PWD" tests/linux/rig python3 -m pytest -q tests/linux/test_boot.py'
  ```

  Python 3.15 (Fedora Rawhide's) works the same way, with the `python315` dev shell and `build-py315`. Little
  of its package set is in the binary cache, so build it first at low parallelism
  (`nix build .#devShells.x86_64-linux.python315 --max-jobs 2 --cores 2`). It has no PyQt6, so the tests
  of the Qt fixture and of the Qt Wayland clients fail in it.
* Meson also registers suites of its own: `nix develop . -c meson test -C build --suite lint --suite linux-unit --suite linux-rig`.
* Run heavy browser and desktop rig suites **sequentially** rather than concurrently to avoid CPU contention on timing assertions (such as large-page load bounds).

### Common Targeted Suites

* AT-SPI desktop controls (GTK/Qt/wx): `tests/linux/test_atspiObjects.py`, `tests/linux/test_usable.py`
* NVDA's own wxGTK dialogs/menus: `tests/linux/test_ownGui.py`
* Browse Mode (Firefox / Chromium / engine): `tests/linux/test_browseUsable.py`, `tests/linux/test_browseMode.py`, `tests/linux/test_browseFeatures.py`, `tests/linux/test_chromium.py`, `tests/linux/test_vbufEngine.py`
* MATE Terminal / VTE: `tests/linux/test_atspiTerminal.py`, `tests/linux/test_terminalApps.py`, `tests/linux/test_terminalWords.py`
* Key capture / process identity: `tests/linux/test_kernelKeys.py`, `tests/linux/test_processIdentity.py`, `tests/linux/test_waylandProxyApp.py`

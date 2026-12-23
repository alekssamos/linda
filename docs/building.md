# Building and testing Linda

To use Linda without a checkout, see [the installation instructions](../readme.md#try-it). To propose a change, read [Contributing to Linda](../CONTRIBUTING.md) first. Work on distribution packages is coordinated in [issue #232](https://github.com/getlinda/linda/issues/232).

The Linux entry point is [source/linda.py](../source/linda.py). The [Linux platform layer](../source/linuxPlatform/) connects NVDA to Linux. The [engine](../engine/) holds the native libraries and keyboard helper.

## Build from a checkout

Run these commands from the repository root. To build the complete Nix package, run `nix build`. The resulting command is `./result/bin/linda`. Running it starts Linda on your desktop and replaces a copy already running there.

For development, enter the shell that supplies the compilers, Python modules and application data.

```sh
nix develop
```

Run the remaining commands in this section **inside that shell**. Configure a new build directory once.

```sh
meson setup build \
  -Dcldr_data="$LINDA_NVDA_CLDR_DIR" \
  -Dlouis_tables="$LINDA_LOUIS_TABLES_DIR" \
  -Despeak_library="$LINDA_ESPEAK_LIB" \
  -Despeak_data="$LINDA_ESPEAK_DATA_DIR" \
  -Dicu_lib_dir="$LINDA_ICU_LIB_DIR" \
  -Dmathcat_library="$LINDA_MATHCAT_LIB" -Dmathcat_data="$LINDA_MATHCAT_DIR" \
  -Dopenevv_driver="$LINDA_OPENEVV_DRIVER_DIR" \
  -Dcargo_vendor_dir="$LINDA_CARGO_VENDOR_DIR"
```

For a build directory created before the MathCATForC split, register the new options with `meson configure` first. This also selects the smaller set of engine dependencies.

```sh
meson configure build -Dmathcat_library="$LINDA_MATHCAT_LIB" \
  -Dmathcat_data="$LINDA_MATHCAT_DIR" -Dcargo_vendor_dir="$LINDA_CARGO_VENDOR_DIR"
```

Compile the native code and generate the application data. Repeat this step after changing native code.

```sh
meson compile -C build
```

`meson devenv` selects the libraries and data from this build, including translations, dictionaries, braille tables and documentation. To try the checkout on your **own desktop**, run the following command. This replaces your running copy of Linda. Use the test rig below for automated checks.

```sh
LINDA_AUDIO_SINK=pipewire meson devenv -C build linda
```

### Other Python versions

The default development shell uses Python 3.13. For Python 3.14 or 3.15, start a fresh terminal in the checkout and enter `nix develop .#python314` or `nix develop .#python315`. Use the same setup options, change `build` to `build-py314` or `build-py315` throughout, and add `-Dpython="$(command -v python3)"` to the setup command.

The Python 3.15 shell lacks PyQt6, so tests using Qt fixtures need another shell. [AGENTS.md](../AGENTS.md#build-and-test-commands) covers building the shell with limited parallelism. When using uv for tests, include the `linux-tests` and `unit-tests` dependency groups.

## Run tests in the development shell

The [rig](../tests/linux/rig) provides a private display, session bus, accessibility bus and sound server. Keep desktop and browser suites sequential because some tests measure response times. Tests that need control of real keyboards run in the flake's virtual machines.

List the checks available in your build and run the lint and installation checks.

```sh
meson test -C build --list
meson test -C build --suite lint --suite portable --suite packaging --print-errorlogs
```

Meson also registers Linux unit, harness and audio checks when their dependencies are present.

```sh
meson test -C build --suite linux-unit --suite linux-rig --suite linux-audio
```

For an individual desktop test, run pytest through `meson devenv` and the rig. This example starts a private X11 session with Marco.

```sh
LINDA_RIG_WM=marco meson devenv -C build --workdir "$PWD" \
  tests/linux/rig python3 -m pytest -q tests/linux/test_atspiObjects.py
```

For Wayland, select a compositor.

```sh
LINDA_RIG_COMPOSITOR=sway meson devenv -C build --workdir "$PWD" \
  tests/linux/rig python3 -m pytest -q tests/linux/test_waylandProxyApp.py
```

For the Rust virtual buffer engine, run Cargo from `engine` so it finds the rig runner.

```sh
(cd engine && cargo test --offline -p linda-vbufengine)
```

See [tests by component](../AGENTS.md#common-targeted-suites) for browser, terminal and keyboard tests.

## Build with distribution tools

Meson also supports a build outside Nix. The installed launcher uses the interpreter selected at configure time. Activate your virtual environment before setup or pass `-Dpython=/absolute/path/to/python3`. For a package, choose an interpreter that will exist on the user's system.

### Dependencies

* Use Meson 1.4 or newer, Ninja, pkg-config, gettext, a C++20 compiler, Rust 1.89 or newer with Cargo, and libclang. Install the development files for PipeWire, AT-SPI, ICU and liblouis.
* Use Python 3.13 or newer. [meson.build](../meson.build) lists and probes required modules and GObject typelibs. Read its warnings about optional modules, including `brlapi`, `pywayland`, `fast_diff_match_patch`, `fuzzysearch` and `bleak`. For example, BRLTTY needs BrlAPI bindings for the selected interpreter.
* Linda needs wxPython 4.3.2 or newer for accessible GTK lists. With `-Dprivate_modules=/absolute/path`, Meson and Linda look in that directory before the interpreter's own modules. This lets a package provide its own wxPython.
* Install [MathCATForC 0.7.2 and its rules](../packaging/mathcat/README.md) as a separate runtime dependency. Meson checks for `libmathcat_c.so.0.7.2` in the library directory and `mathcat/Rules` under the data directory. For other locations pass `-Dmathcat_library=/absolute/path/to/the/library` and `-Dmathcat_data=/absolute/path/to/mathcat`. The latter contains `Rules`. The libraries-only and standalone keyboard service builds need neither.
* Install liblouis and matching Python bindings. Versions before 3.35 lack the table-language support Linda uses. In that case Linda falls back to the interface language.
* Provide Unicode CLDR annotations with `-Dcldr_annotations=PATH` pointing to the directory containing `annotations` and `annotationsDerived`. Distribution packages include `unicode-cldr-core`, `cldr-emoji-annotation` and `unicode-cldr`. Alternatively, `-Dcldr_data=PATH` selects the generated dictionaries from NV Access's nvda-cldr repository.

### Configure and stage an installation

Use a separate directory for the distribution build. These commands stage files under `build-native/stage` so you can inspect them without installing them on the host.

```sh
meson setup build-native --prefix=/usr
meson compile -C build-native
meson test -C build-native --suite portable --suite packaging --print-errorlogs
meson install -C build-native --no-rebuild --destdir "$PWD/build-native/stage"
```

Check the launcher in `usr/bin`, the Python tree and data in `usr/share/linda`, the native libraries under the configured library directory, and the helper under `usr/libexec/linda`. The install also includes a desktop entry, metainfo, manual pages and the licence. Use `-Dkeyd_service=true` to include the systemd unit, system user, uinput configuration, polkit action and SELinux policy for the keyboard service.

### Build options

* The Nix build uses NVDA's pinned eSpeak NG. A distribution build defaults to the system library and its data. Use `espeak_library` and `espeak_data` to select a matching pair.
* [The Python binding](../source/libmathcat_py.py) loads MathCATForC through ctypes. Upgrading Python does not require rebuilding MathCAT.
* The Wine bridge and openevv driver need separate build options. See [meson.options](../meson.options) for `wine_bridge`, `prebuilt_wine`, `openevv_driver` and the full option list.
* A `meson dist` release archive carries the built documentation. Use `prebuilt_docs` to name another copy. With either source of prebuilt documentation, the build can omit lxml and the Markdown extensions used to generate the guides.

The [openSUSE Build Service guide](../packaging/obs/README.md) shows how the Tumbleweed RPMs are built offline.

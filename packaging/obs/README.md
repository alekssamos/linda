# Building Linda on the openSUSE Build Service

The first target is openSUSE Tumbleweed on x86-64. All three builds run offline.
Linda and its Python package use Tumbleweed's Python 3.13, the interpreter its `python3-louis` package is built for.

* `linda-python` builds wxPython 4.3.2 with its bundled wxWidgets 3.3.4 for accessible GTK lists.
  The build tests Linda's tray icon setup on a virtual X display. It uses GTK's status icon
  because the AppIndicator backend crashes when Linda sets the icon before creating the menu.
  It also installs `detect-secrets` for log redaction. Only Linda imports from
  `/usr/lib64/linda/python`. Neither module replaces a system module.
* `mathcat-for-c` supplies the [MathCAT C interface and rules](../mathcat/README.md).
  Its Cargo build is independent of Linda's engine and Python version.
* `linda` builds the screen reader, its native libraries and the separate
  `linda-keyd` service RPM. X11 can run without the service. This recipe leaves out the Wine
  bridge and openevv. The distribution supplies eSpeak NG, ICU, liblouis and CLDR.

## Prepare the sources

Use a clean checkout with a full Meson build directory configured as in the
[build instructions](../../AGENTS.md). Preparing sources needs internet access for the
MathCATForC archive, the two Python source distributions and any crates missing from Cargo's cache. From the repository root run

```sh
work=$(mktemp -d)
nix develop .#obs -c python3 packaging/obs/prepare.py "$work/sources"
nix develop .#obs -c env LINDA_OBS_SOURCES="$work/sources" \
  tests/linux/rig --bind "$work/sources" python3 -m pytest -q tests/linux/test_obsPackaging.py
```

Use `--build-dir DIR` for a build directory other than `build`. The output directory must be new.
The script verifies the Python downloads against `uv.lock` and MathCATForC against its
pinned checksum. It runs `meson dist` with the translated guides for Linda. Only the
separate MathCATForC source package needs Cargo and its own `vendor.tar.zst`.
When updating an existing OBS checkout, remove any old `linda/vendor.tar.zst` file. The RPM version adds the commit time
in UTC and short hash to the numeric release so snapshots sort in order.
Nothing is uploaded. Keep the generated archives out of Git.

## Build in OBS

Use a project with an openSUSE Tumbleweed repository and x86-64 enabled.
Create three source packages named `linda-python`, `mathcat-for-c` and `linda` in the same project.
Each takes the files directly inside the matching directory under `$work/sources`.
The [OBS command line guide](https://openbuildservice.org/help/manuals/obs-user-guide/cha-obs-osc)
covers signing in and checking out a project.

For **new** packages, from the project checkout run

```sh
osc mkpac mathcat-for-c
osc mkpac linda-python
osc mkpac linda
cp "$work/sources/mathcat-for-c/"* mathcat-for-c/
cp "$work/sources/linda-python/"* linda-python/
cp "$work/sources/linda/"* linda/
osc addremove mathcat-for-c linda-python linda
osc status
```

Review the staged sources before publishing them. Build `mathcat-for-c` and `linda-python`
first. OBS uses both packages to satisfy Linda's build dependencies.

```sh
osc commit mathcat-for-c -m "Build MathCATForC and its rules"
osc results mathcat-for-c
osc commit linda-python -m "Build Linda's private Python modules"
osc results linda-python
osc commit linda -m "Build Linda and its keyboard service"
osc results linda
```

For later snapshots update only the packages whose sources changed. Remove an old
version's tarball from the OBS checkout when its filename changes.
If Tumbleweed changes its default Python, check the interpreter used by `python3-louis`
and update the two Python-dependent specs together. Keep the versions in `linda-python.spec` aligned with `uv.lock`.

## Check an installation

Install the four RPMs together on a disposable Tumbleweed desktop. Run `linda --help` and
`linda --session-report` as a regular user. Check the settings category list with speech.
For Wayland, [check the keyboard service](../../docs/wayland.md#check-the-service).
The package respects the distribution's service preset. If the service is disabled,
run `sudo systemctl enable --now linda-keyd`. The package ships the SELinux module
for manual installation on enforcing systems.

Tumbleweed's `rpmlint` flags the existing `linda-keyd` polkit action as `polkit-user-privilege`.
It grants the active local session access to the keyboard service. Review that policy
before submitting the package to a distribution.

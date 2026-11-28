#!/usr/bin/env bash
# Builds Linda without Nix and packs the install with nfpm. Run inside a distribution's container by
# .github/workflows/packages.yml, as root, with uv and nfpm on PATH:
#
#   BASE_PYTHON=/usr/bin/python3.13 LINDA_VERSION=2026.3.1 build-packages.sh deb
#
# BASE_PYTHON is the distribution's Python 3.13: NVDA pins that interpreter, and the program's
# launcher ends up running the virtual environment this script creates from it at
# /usr/lib/linda/venv. wxPython, PyGObject and python-louis stay the distribution's, because PyPI has
# no Linux wheels for the first two; everything else goes into the environment. wxPython 4.3.2 is
# tried there first (NVDA's release needs 4.3 on GTK, where 4.2 hands list controls to AT-SPI as an
# empty panel), and a failed build leaves the distribution's 4.2 in use.
set -euo pipefail

format="${1:?usage: build-packages.sh <deb|rpm>}"
: "${LINDA_VERSION:?LINDA_VERSION must be set}"
: "${BASE_PYTHON:?BASE_PYTHON must be set}"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

venv=/usr/lib/linda/venv
staging=/staging
builddir="$root/build-package"

step() { printf '\n==> %s\n' "$*"; }

# The tag names the release; source/buildVersion.py names the program's own version. A mismatch would
# label a build as something it is not.
step "Version"
source_version="$(
	sed -n -E 's/^version_(year|major|minor) = ([0-9]+).*/\2/p' source/buildVersion.py | paste -sd.
)"
if [ "$source_version" != "$LINDA_VERSION" ]; then
	printf 'error: the version %s does not match source/buildVersion.py, which says %s\n' \
		"$LINDA_VERSION" "$source_version" >&2
	exit 1
fi
printf '%s\n' "$LINDA_VERSION"

# Rust comes before the Python packages: three of them are Rust extensions with no Python 3.13
# wheel, and building those needs cargo on PATH.
step "Rust"
if ! command -v cargo >/dev/null 2>&1; then
	curl --proto '=https' --tlsv1.2 -fsSL -o /tmp/rustup.sh https://sh.rustup.rs
	# From a file: sh may stop reading a piped script early, which pipefail reads as curl failing.
	sh /tmp/rustup.sh -y --profile minimal --no-modify-path
fi
export PATH="$HOME/.cargo/bin:$PATH"
cargo --version

step "Python environment"
rm -rf "$venv" "$staging" "$builddir"
mkdir -p "$(dirname "$venv")"
uv venv --system-site-packages --python "$BASE_PYTHON" "$venv"
python="$venv/bin/python3.13"
# uv names the interpreter python3.13; make sure, whatever it did. The links are then pointed at the
# version-named binary itself, so the package runs 3.13 even where /usr/bin/python3 is another
# version.
if [ ! -e "$python" ]; then
	ln -s python "$venv/bin/python3.13"
fi
base_python_real="$(readlink -f "$BASE_PYTHON")"
for name in python python3 python3.13; do
	ln -sfn "$base_python_real" "$venv/bin/$name"
done
"$python" -c 'import sys; assert sys.version_info[:2] == (3, 13), sys.version'

step "Python packages"
# fast-diff-match-patch and fuzzysearch have no wheel past CPython 3.12 and build through maturin,
# xkbcommon has no wheel at all and builds through cffi. Without isolation they build against what
# the environment holds, so these are here first; maturin is only a build tool and goes afterwards.
uv pip install --python "$python" --no-progress setuptools wheel cffi maturin
uv pip install --python "$python" --no-progress --no-build-isolation \
	-r .github/packaging/requirements.txt
uv pip uninstall --python "$python" maturin >/dev/null 2>&1 || true

step "wxPython 4.3.2 (falls back to the distribution's)"
if uv pip install --python "$python" --no-progress "wxPython==4.3.2"; then
	if ! "$python" -c 'import wx' >/dev/null 2>&1; then
		echo "wxPython 4.3.2 does not import; dropping it"
		uv pip uninstall --python "$python" wxPython >/dev/null 2>&1 || true
	fi
else
	echo "wxPython 4.3.2 could not be built; the distribution's is used"
fi
if "$python" -c 'import wx' >/dev/null 2>&1; then
	"$python" -c 'import wx; print("wxPython", wx.version())'
else
	echo "::warning::no wxPython in the environment; relying on the distribution's at run time"
fi

# bindgen, which the PipeWire bindings use, looks for libclang where the distribution keeps it.
if [ -z "${LIBCLANG_PATH:-}" ]; then
	libclang="$(find /usr/lib /usr/lib64 -maxdepth 4 -name 'libclang.so' 2>/dev/null | head -n 1 || true)"
	if [ -n "$libclang" ]; then
		export LIBCLANG_PATH="$(dirname "$libclang")"
	fi
fi

# The revision include/nvda-cldr pins; nix/nvda-cldr.nix and tools/check-upstream-edits hold the same.
step "CLDR data"
cldr=/tmp/nvda-cldr
rm -rf "$cldr"
git init --quiet "$cldr"
git -C "$cldr" remote add origin https://github.com/nvaccess/nvda-cldr
git -C "$cldr" fetch --quiet --depth 1 origin 98f615984e19cfe94909ee414986e146982c2a79
git -C "$cldr" checkout --quiet FETCH_HEAD
test -d "$cldr/locale"

step "Meson"
PATH="$venv/bin:$PATH" meson setup "$builddir" \
	--prefix=/usr \
	--buildtype=release \
	-Dcldr_data="$cldr" \
	-Dkeyd_service=true
PATH="$venv/bin:$PATH" meson compile -C "$builddir"
DESTDIR="$staging" PATH="$venv/bin:$PATH" meson install -C "$builddir" --no-rebuild

step "The program's environment and version"
mkdir -p "$staging/usr/lib/linda"
cp -a "$venv" "$staging/usr/lib/linda/venv"
# NVDA's Windows build writes this beside buildVersion.py; without it the program reports the
# development version, since it runs from a folder that has no git checkout above it.
cat >"$staging/usr/share/linda/source/_buildVersion.py" <<EOF
version = "$LINDA_VERSION"
publisher = "Linda"
updateVersionType = "stable"
version_build = 0
EOF

step "Checks"
missing() {
	printf 'error: the install lacks %s\n' "$*" >&2
	exit 1
}
test -x "$staging/usr/bin/linda" || missing "$staging/usr/bin/linda"
test -x "$staging/usr/bin/linda-say" || missing "$staging/usr/bin/linda-say"
# The launcher has to run the environment, not the distribution's bare interpreter: the packages
# installed above are only visible through it.
if ! grep -qF "$venv/bin/python3.13" "$staging/usr/bin/linda"; then
	echo "error: the launcher does not run $venv/bin/python3.13:" >&2
	sed -n 1,5p "$staging/usr/bin/linda" >&2
	exit 1
fi
test -f "$staging/usr/share/linda/source/linda.py" || missing "$staging/usr/share/linda/source/linda.py"
test -f "$staging/usr/share/linda/user_docs/en/userGuide.html" ||
	missing "$staging/usr/share/linda/user_docs/en/userGuide.html"
# The libraries go where the distribution's libdir points, which on Debian is not /usr/lib.
pkglib="$(dirname "$(find "$staging/usr" -name libpwsink.so -print -quit)")"
[ "$pkglib" != . ] || missing "the native libraries, under $staging/usr"
for name in libnvdaVbuf.so libbre_vbuf.so; do
	test -f "$pkglib/$name" || missing "$pkglib/$name"
done
test -x "$pkglib/linda-keyd" || missing "$pkglib/linda-keyd"
# -Dkeyd_service=true, so a Wayland session has the helper's unit to start.
test -f "$staging/usr/lib/systemd/system/linda-keyd.service" ||
	missing "$staging/usr/lib/systemd/system/linda-keyd.service"
test -f "$staging/usr/share/polkit-1/actions/io.github.mudb0y.linda.keyd.policy" ||
	missing "$staging/usr/share/polkit-1/actions/io.github.mudb0y.linda.keyd.policy"
# The environment as the package will have it, not as the build machine has it.
"$staging/usr/lib/linda/venv/bin/python3.13" - <<'PY'
import gi

for namespace, version in (("Atspi", "2.0"), ("Gdk", "3.0"), ("GdkX11", "3.0"), ("Gtk", "3.0")):
	gi.require_version(namespace, version)

import bleak  # noqa: E402
import configobj  # noqa: E402
import cryptography  # noqa: E402
import detect_secrets  # noqa: E402
import fast_diff_match_patch  # noqa: E402
import fuzzysearch  # noqa: E402
import gi.repository.Atspi  # noqa: E402,F401
import gi.repository.Gtk  # noqa: E402,F401
import l2m4m  # noqa: E402,F401
import louis  # noqa: E402
import lxml  # noqa: E402
import markdown  # noqa: E402
import markdown_link_attr_modifier  # noqa: E402,F401
import mdx_gh_links  # noqa: E402,F401
import mdx_truly_sane_lists  # noqa: E402,F401
import nh3  # noqa: E402
import pymdownx  # noqa: E402,F401
import pyphen  # noqa: E402
import regex  # noqa: E402
import requests  # noqa: E402
import rpyc  # noqa: E402
import schedule  # noqa: E402
import serial  # noqa: E402
import url_normalize  # noqa: E402
import xkbcommon  # noqa: E402,F401
import Xlib  # noqa: E402,F401

print("environment imports")
PY

step "nfpm"
mkdir -p dist
LINDA_VERSION="$LINDA_VERSION" LINDA_STAGING="$staging" nfpm pkg \
	--config .github/packaging/linda.yaml \
	--packager "$format" \
	--target "dist/"
ls -l dist/

case "$format" in
deb)
	dpkg-deb --info dist/*.deb
	# grep reads to the end rather than stopping at the match, or pipefail would read dpkg-deb's
	# SIGPIPE as a failure.
	dpkg-deb --contents dist/*.deb | grep -E ' ./usr/share/linda/source/linda\.py$' >/dev/null
	;;
rpm)
	rpm -qip dist/*.rpm
	rpm -qlp dist/*.rpm | grep -x '/usr/share/linda/source/linda.py' >/dev/null
	;;
esac

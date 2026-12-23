#!/usr/bin/env bash
# Builds Linda without Nix, from a Python no distribution has to supply, and packs the result with
# nfpm. Run inside a distribution's container by .github/workflows/packages.yml, as root, with uv
# and nfpm on PATH:
#
#   LINDA_VERSION=2026.3.1 [LINDA_PREBUILT_WINE=/path] build-packages.sh [deb|rpm|all]
#
# LINDA_PREBUILT_WINE names a directory holding bin/, bin64/ and bin32/ of the Wine bridge's PE
# binaries, as wine/Makefile's install lays them out; without it they are built here, which needs
# a cross toolchain this image does not carry.
#
# Everything whose version the program's behaviour depends on travels inside the package: CPython
# 3.13 from python-build-standalone, the Python packages (wxPython 4.3.2, PyGObject, the rest),
# eSpeak NG with its data, liblouis with its tables, MathCATForC with its rules, ICU, and BRLTTY's
# BrlAPI client with its Python binding. What stays the system's is what
# cannot sensibly leave it: GTK and its typelibs, AT-SPI, the PipeWire client, X11 and Wayland,
# libstdc++. So the package does not care which Python, ICU or liblouis its distribution has, or
# whether it has them at all, and one build serves every distribution whose glibc is 2.36 or newer.
#
# The build runs on the oldest distribution worth supporting: a library built against a newer glibc
# or GLib will not load on an older one, and the reverse is what portability here means.
set -euo pipefail

format="${1:?usage: build-packages.sh <deb|rpm|all>}"
: "${LINDA_VERSION:?LINDA_VERSION must be set}"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

prefix=/usr
pkgdir="$prefix/lib/linda"
pythondir="$pkgdir/python"
venv="$pkgdir/venv"
staging=/staging
builddir="$root/build-package"
work=/tmp/linda-build

# python-build-standalone's release of CPython 3.13, the interpreter NVDA pins. The "install_only"
# flavour is the one with headers, which building the Python packages needs.
python_release=20261124
python_version=3.13.18
python_sha256=86ed5fcc8f99d3d85dad7336af68e914d9ce3559dc760dd6cf1f2d06df6601d5
# The liblouis the package carries: its library, its tables and its Python binding, all of a piece.
# The release nixpkgs gives the Nix build, so braille reads each table's language through
# louis.getTableInfo rather than falling back to the interface language for every table.
louis_version=3.39.0
louis_sha256=629fa8cb0dfd9ad457c5bf47a42f0953b673e62c8ad6b1d03ddc4e2bd20008f1
# eSpeak NG and sonic at the revisions NVDA pins, the same ones nix/espeak-ng.nix fetches; a merge
# that moves a pin there moves it here, and the hash holds the revision to its contents.
espeak_rev=b97de3cf2ad32c1d48c6bd36dfbf57a9c587fedc
espeak_sha256=2cf98f4c973f451aaacafc6e56f7c8f28f2f64804fb7dc31f060b48c724c25a2
sonic_rev=b93885dcb70aae50c6f76b0fe4e0868f029a077e
sonic_sha256=b76d832649306b53e716c271014c0b8f89f6bcefc43e5068a2eca3cf1946324c
# BRLTTY's BrlAPI client, which is how the program reaches a braille display: the release nixpkgs
# gives nix/brlapi.nix, whose client library and Python binding that file keeps and whose daemon
# stays the system's.
brltty_version=6.9.1
brltty_sha256=822de2c87b4409fdf02d6154d1b46856c3539d3ea89c65aef3430f2773677f76

step() { printf '\n==> %s\n' "$*"; }
fail() {
	printf 'error: %s\n' "$*" >&2
	exit 1
}

# The first three parts of the version are source/buildVersion.py's, the NVDA the program is, and
# must not move: NV Access does not tag Linda's releases, and a version of Linda's own would name an
# NVDA that does not exist. A fourth part is the build number, the commit's time in Unix seconds, as
# in 2026.3.1.1764446000, so that two builds of the same NVDA are told apart and the later one
# compares newer; a commit hash sorts by its first digits and would not.
step "Version"
source_version="$(
	sed -n -E 's/^version_(year|major|minor) = ([0-9]+).*/\2/p' source/buildVersion.py | paste -sd.
)"
case "$LINDA_VERSION" in
	"$source_version" | "$source_version".*) ;;
	*)
		fail "the version $LINDA_VERSION does not start with source/buildVersion.py's $source_version"
		;;
esac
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

step "Python $python_version"
rm -rf "$pythondir" "$venv" "$staging" "$builddir" "$work"
mkdir -p "$work" "$pkgdir"
curl -fsSL -o "$work/python.tar.gz" \
	"https://github.com/astral-sh/python-build-standalone/releases/download/${python_release}/cpython-${python_version}+${python_release}-x86_64-unknown-linux-gnu-install_only.tar.gz"
echo "${python_sha256}  $work/python.tar.gz" | sha256sum -c -
tar -xzf "$work/python.tar.gz" -C "$work"
mv "$work/python" "$pythondir"
base_python="$pythondir/bin/python3.13"
test -x "$base_python" || fail "the Python archive holds no $base_python"
# In the prefix the package uses, so that the venv's own links and the launcher name paths that
# still exist once installed.
"$base_python" -c 'import sys; assert sys.version_info[:2] == (3, 13), sys.version'
"$base_python" -m venv --without-pip "$venv"
python="$venv/bin/python3.13"
test -e "$python" || fail "the environment has no $python"
"$python" -c 'import sys; assert sys.version_info[:2] == (3, 13), sys.version'
# python-config, which the interpreter's build systems ask for by name — wxPython's waf refuses to
# configure without it — is beside the interpreter it describes.
export PATH="$pythondir/bin:$venv/bin:$PATH"

step "Python packages"
# The interpreter's own pkg-config files, which PyGObject asks for by name, and the environment's,
# where pycairo writes the one PyGObject looks for.
export PKG_CONFIG_PATH="$pythondir/lib/pkgconfig:$venv/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
# fast-diff-match-patch and fuzzysearch have no wheel past CPython 3.12 and build through maturin,
# xkbcommon has no wheel at all and builds through cffi. Without isolation they build against what
# the environment holds, so the build tools are here first. Cython is what compiles BrlAPI's Python
# binding, at the version nix/brlapi.nix takes from its pinned nixpkgs.
uv pip install --python "$python" --no-progress \
	setuptools wheel cffi maturin meson meson-python ninja "cython==3.3.0"
# PyGObject asks the target Python where pycairo keeps py3cairo.h, and finds nothing when pycairo is
# built in the same resolve, because uv installs a resolve's wheels only once all of them are built.
# So pycairo goes in first, on its own.
uv pip install --python "$python" --no-progress "pycairo==1.29.2"
uv pip install --python "$python" --no-progress --no-build-isolation \
	-r .github/packaging/requirements.txt
uv pip uninstall --python "$python" maturin >/dev/null 2>&1 || true

step "wxPython 4.3.2"
# Under 4.2 on GTK a list control reaches AT-SPI as an empty panel, which flake.nix names as the
# reason for 4.3; the distribution's wxPython is built for the distribution's Python anyway, so there
# is nothing to fall back to and the build stops rather than pack a program that cannot open a window.
uv pip install --python "$python" --no-progress "wxPython==4.3.2"
"$python" -c 'import wx; print("wxPython", wx.version())' ||
	fail "wxPython 4.3.2 was built but does not import"

# bindgen, which the PipeWire bindings use, looks for libclang where the distribution keeps it.
if [ -z "${LIBCLANG_PATH:-}" ]; then
	libclang="$(find /usr/lib /usr/lib64 -maxdepth 4 -name 'libclang.so' 2>/dev/null | head -n 1 || true)"
	if [ -n "$libclang" ]; then
		export LIBCLANG_PATH="$(dirname "$libclang")"
	fi
fi

step "eSpeak NG"
# The fork NVDA pins, built as NVDA builds it (nix/espeak-ng.nix): sonic linked in statically, Klatt
# and speechPlayer on, and no audio output of its own, so the library holds no code that could open
# a sound device. Library and data come from one build, so the voices and the code reading them
# agree; the distribution's own eSpeak would neither be that revision nor be there at all on the
# machine that installs the package.
espeak_dir="$pkgdir/espeak"
rm -rf "$work/sonic" "$work/espeak" "$work/espeak-ng" "$espeak_dir"
mkdir -p "$work/sonic" "$work/espeak"
curl -fsSL -o "$work/sonic.tar.gz" \
	"https://codeload.github.com/waywardgeek/sonic/tar.gz/$sonic_rev"
echo "$sonic_sha256  $work/sonic.tar.gz" | sha256sum -c -
tar -xzf "$work/sonic.tar.gz" -C "$work/sonic" --strip-components=1
# Optimised, which sonic's own Makefile leaves out, and position-independent for a shared library.
cc -O2 -fPIC -c "$work/sonic/sonic.c" -o "$work/sonic/sonic.o"
ar rcs "$work/sonic/libsonic.a" "$work/sonic/sonic.o"
curl -fsSL -o "$work/espeak.tar.gz" \
	"https://codeload.github.com/nvaccess/espeak-ng/tar.gz/$espeak_rev"
echo "$espeak_sha256  $work/espeak.tar.gz" | sha256sum -c -
tar -xzf "$work/espeak.tar.gz" -C "$work/espeak" --strip-components=1
# The emoji dictionaries are left out, as NVDA leaves them out, and the patch is the one without
# which a mark after a full stop is never reported.
rm -f "$work/espeak/dictsource"/*_emoji
patch -p1 -d "$work/espeak" <nix/patches/espeak-keep-tags-after-full-stop.patch
cmake -S "$work/espeak" -B "$work/espeak-ng" -G Ninja \
	-DCMAKE_BUILD_TYPE=Release \
	-DCMAKE_INSTALL_PREFIX="$espeak_dir" \
	-DBUILD_SHARED_LIBS=ON \
	-DUSE_ASYNC=OFF \
	-DUSE_KLATT=ON \
	-DUSE_LIBPCAUDIO=OFF \
	-DUSE_LIBSONIC=ON \
	-DUSE_MBROLA=OFF \
	-DUSE_SPEECHPLAYER=ON \
	-DENABLE_TESTS=OFF \
	-DESPEAK_BUILD_MANPAGES=OFF \
	-DESPEAK_COMPAT=OFF \
	-DSONIC_LIB="$work/sonic/libsonic.a" \
	-DSONIC_INC="$work/sonic"
cmake --build "$work/espeak-ng" --parallel "$(nproc)"
cmake --install "$work/espeak-ng"
espeak_lib="$(find "$espeak_dir" -name 'libespeak-ng.so.1' -print -quit)"
[ -n "$espeak_lib" ] || fail "the eSpeak NG build installed no libespeak-ng.so.1"
espeak_data="$(find "$espeak_dir" -type d -name espeak-ng-data -print -quit)"
[ -n "$espeak_data" ] || fail "the eSpeak NG build installed no espeak-ng-data directory"
test -d "$espeak_data/voices/!v" || fail "$espeak_data holds no voices"

step "liblouis $louis_version"
# Library, tables and the Python binding from one source, so that the three agree; the binding is
# pointed at the carried library by path, because a soname would send the loader looking for the
# distribution's.
louis_prefix="$pkgdir/liblouis"
curl -fsSL -o "$work/liblouis.tar.gz" \
	"https://github.com/liblouis/liblouis/releases/download/v${louis_version}/liblouis-${louis_version}.tar.gz"
echo "${louis_sha256}  $work/liblouis.tar.gz" | sha256sum -c -
tar -xzf "$work/liblouis.tar.gz" -C "$work"
(
	cd "$work/liblouis-$louis_version"
	./configure --prefix="$louis_prefix" --disable-static
	make -j"$(nproc)"
	make install
)
louis_soname="$(
	cd "$louis_prefix/lib" && ls liblouis.so.[0-9]* 2>/dev/null | grep -E '^liblouis\.so\.[0-9]+$' | head -n 1
)"
[ -n "$louis_soname" ] || fail "the liblouis build produced no liblouis.so.MAJOR"
louis_tables="$louis_prefix/share/liblouis/tables"
test -f "$louis_tables/en-us-g2.ctb" || fail "$louis_tables holds no liblouis tables"
site_packages="$("$python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
mkdir -p "$site_packages/louis"
sed "s|###LIBLOUIS_SONAME###|$louis_prefix/lib/$louis_soname|" \
	"$work/liblouis-$louis_version/python/louis/__init__.py.in" >"$site_packages/louis/__init__.py"
# The program reads each table's language through getTableInfo; a binding without it would take
# the interface language for every table's, which this pin is there to avoid.
LD_LIBRARY_PATH="$louis_prefix/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
	"$python" -c 'import louis; assert hasattr(louis, "getTableInfo") and hasattr(louis.liblouis, "lou_freeTableInfo")' ||
	fail "the louis binding lacks getTableInfo"

step "MathCATForC 0.7.2"
# The C interface and its matching rules are one runtime, built as packaging/mathcat/README.md says:
# the upstream archive at the revision source.json pins, the catch-panics patch and the locked crate
# that carries the rules, independent of the engine's Cargo workspace.
mathcat_prefix="$pkgdir/mathcat"
mathcat_rev=d6b7ecce8e83ea11775fb1cc3c92b386de1957cb
mathcat_sha256=2849c4a21312ac8e84401a33334a2ae077557d19f48e54b764cc32eed2689be9
rm -rf "$work/mathcat" "$work/mathcat.tar.gz" "$mathcat_prefix"
mkdir -p "$work/mathcat"
curl -fsSL -o "$work/mathcat.tar.gz" \
	"https://codeload.github.com/daisy/MathCATForC/tar.gz/$mathcat_rev"
echo "${mathcat_sha256}  $work/mathcat.tar.gz" | sha256sum -c -
tar -xzf "$work/mathcat.tar.gz" -C "$work/mathcat" --strip-components=1
patch -p1 -d "$work/mathcat" <packaging/mathcat/catch-panics.patch
cp packaging/mathcat/Cargo.lock "$work/mathcat/Cargo.lock"
(
	cd "$work/mathcat"
	mkdir -p .cargo
	cargo vendor --locked --versioned-dirs vendor >.cargo/config.toml
	cargo build --frozen --release
)
(
	# install.sh reads the upstream LICENSE from the source root it is run in.
	cd "$work/mathcat"
	sh "$root/packaging/mathcat/install.sh" \
		target/release/liblibmathcat_c.so \
		vendor/mathcat-0.7.2 \
		"$mathcat_prefix/lib" "$mathcat_prefix/share"
)
mathcat_library="$mathcat_prefix/lib/libmathcat_c.so.0.7.2"
mathcat_data="$mathcat_prefix/share/mathcat"
test -f "$mathcat_library" || fail "the MathCATForC build installed no libmathcat_c.so.0.7.2"
test -s "$mathcat_data/Rules/prefs.yaml" || fail "$mathcat_data holds no MathCAT rules"

step "ICU"
# The program loads libicuuc and libicui18n by name from a directory it is told; a distribution's
# ICU changes its soname with every release, so the build carries its own, data library included.
# The launcher puts this directory on the search path, so it carries the libraries below as well.
lib_dir="$pkgdir/lib"
mkdir -p "$lib_dir"
icu_major="$(pkg-config --modversion icu-uc | cut -d. -f1)"
for name in libicuuc libicui18n libicudata; do
	lib="$(find /usr/lib /usr/lib64 -maxdepth 2 -name "$name.so.$icu_major" -print -quit 2>/dev/null || true)"
	[ -n "$lib" ] || fail "no $name.so.$icu_major to carry"
	cp -L "$lib" "$lib_dir/"
done
printf 'ICU %s\n' "$icu_major"

step "The libraries a distribution may not have at this soname"
# wxGTK links these against the soname the build's distribution gives them, and the distributions
# disagree: Ubuntu has no libjpeg.so.62, Fedora has no libwebp.so.7, and a newer libtiff, libdeflate
# or PCRE2 moves its soname with the release. A package that depended on them would install on one
# system and not on the next, so it carries its own. They are small leaf libraries, and whatever
# they need in turn travels with them — libtiff asks for libjbig and libLerc, which a distribution
# renamed or dropped — except the few every system has: libc, libm, the C++ runtime, zlib, lzma
# and zstd, each a dependency the package already declares or the system cannot do without.
carry_library() {
	soname="$1"
	if [ -e "$lib_dir/$soname" ]; then
		return 0
	fi
	lib="$(find /usr/lib /usr/lib64 -maxdepth 2 -name "$soname" -print -quit 2>/dev/null || true)"
	[ -n "$lib" ] || fail "no $soname to carry"
	cp -L "$lib" "$lib_dir/"
	for need in $(objdump -p "$lib" | awk '$1 == "NEEDED" {print $2}'); do
		case "$need" in
		libc.so.* | libm.so.* | libdl.so.* | libpthread.so.* | librt.so.* | \
		libgcc_s.so.* | libstdc++.so.* | libz.so.* | liblzma.so.* | libzstd.so.*) ;;
		*) carry_library "$need" ;;
		esac
	done
}
for soname in libjpeg.so.62 libwebp.so.7 libwebpdemux.so.2 libtiff.so.6 libdeflate.so.0 libpcre2-32.so.0; do
	carry_library "$soname"
done
ls "$lib_dir"

step "BrlAPI client $brltty_version"
# The program talks to a braille display through BRLTTY's BrlAPI and nothing else: the daemon and its
# display drivers stay the system's, because they own the device. What is carried is the client, the
# way nix/brlapi.nix carries it: the binding is a binary module built for one interpreter and linked
# against one SONAME, and a distribution's is built for another interpreter against another release.
# Without it the braille driver's import fails, the driver reports itself unavailable, and the
# program starts with no braille and nothing in the log to say why.
brlapi_source="$work/brltty-$brltty_version"
curl -fsSL -o "$work/brltty.tar.gz" \
	"https://brltty.app/archive/brltty-$brltty_version.tar.gz"
echo "${brltty_sha256}  $work/brltty.tar.gz" | sha256sum -c -
tar -xzf "$work/brltty.tar.gz" -C "$work"
(
	cd "$brlapi_source"
	# The environment's interpreter before the base one, so that configure finds the Python with
	# setuptools in it: the binding's setup.py, which make runs with that interpreter, imports it,
	# and the base interpreter has no packages of its own.
	export PATH="$venv/bin:$pythondir/bin:$PATH"
	# The client library and the Python binding only: no daemon, no screen or speech drivers, and
	# none of the bindings for other languages, which would bring their interpreters in as well.
	# /etc is where BrlAPI looks for its authorization key on the systems this package installs on;
	# the socket path is the one BRLTTY's server uses there.
	./configure \
		--prefix="$prefix" \
		--sysconfdir=/etc \
		--localstatedir=/var \
		--with-api-socket-path=/var/lib/BrlAPI \
		--disable-x \
		--disable-polkit \
		--disable-gpm \
		--disable-speech-support \
		--disable-emacs-bindings \
		--disable-java-bindings \
		--disable-lisp-bindings \
		--disable-lua-bindings \
		--disable-ocaml-bindings \
		--disable-tcl-bindings
	make -C Programs all-api-bindings
)
brlapi_module="$(find "$brlapi_source/Bindings/Python" -name 'brlapi.*.so' -print -quit)"
[ -n "$brlapi_module" ] || fail "the BrlAPI build produced no Python module"
# The library's file name is the module's DT_NEEDED, libbrlapi.so.0.8, so the loader finds it by
# that name without a symlink chain the package would have to make.
brlapi_library="$(find "$brlapi_source/Programs" -maxdepth 1 -name 'libbrlapi.so.0.8*' -print -quit)"
[ -n "$brlapi_library" ] || fail "the BrlAPI build produced no client library"
cp "$brlapi_library" "$lib_dir/"
cp "$brlapi_module" "$site_packages/"
# By path, not by soname: a distribution's libbrlapi is another release of the protocol and would
# be found first when both are installed.
patchelf --set-rpath "$lib_dir" "$site_packages/$(basename "$brlapi_module")"
LD_LIBRARY_PATH="$lib_dir${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
	"$python" -c 'import brlapi; brlapi.KEY_CMD_ROUTE' ||
	fail "the BrlAPI module was built but does not import"
printf 'BrlAPI %s\n' "$brlapi_module"

# The revision include/nvda-cldr pins; nix/nvda-cldr.nix and tools/check-upstream-edits hold the same.
step "CLDR data"
cldr=/tmp/nvda-cldr
rm -rf "$cldr"
git init --quiet "$cldr"
git -C "$cldr" remote add origin https://github.com/nvaccess/nvda-cldr
git -C "$cldr" fetch --quiet --depth 1 origin 98f615984e19cfe94909ee414986e146982c2a79
git -C "$cldr" checkout --quiet FETCH_HEAD
test -d "$cldr/locale" || fail "the CLDR checkout holds no locale directory"

step "Meson"
# The environment's interpreter comes first on PATH so that this is the one Meson finds and bakes
# into the launcher: it is the same binary as the carried one, but only its own prefix puts the
# environment's packages on the path the program imports from.
export PATH="$venv/bin:$pythondir/bin:$PATH"
# The launcher runs the package's own interpreter, whose site-packages the program imports from:
# -Dpython names the interpreter Meson probes and bakes into the launcher, and the distribution's
# python3 is not that.
# The Wine bridge's PE binaries are cross-compiled, and the headers and IDL compiler they need are
# newer than this image's: the workflow builds them beside this one and names the directory, so
# meson installs them instead of building them.
prebuilt_wine=()
if [ -n "${LINDA_PREBUILT_WINE:-}" ]; then
	[ -d "$LINDA_PREBUILT_WINE/bin" ] || fail "$LINDA_PREBUILT_WINE holds no bin directory"
	prebuilt_wine=("-Dprebuilt_wine=$LINDA_PREBUILT_WINE")
fi
# The Rust crates come from a vendor directory: tools/cargo-libraries builds offline, and a fresh
# rustup has no cache to build from.
rust_vendor="$work/cargo-vendor"
step "Rust crates"
cargo vendor --locked --manifest-path engine/Cargo.toml "$rust_vendor"
meson setup "$builddir" \
	--prefix="$prefix" \
	-Dpython="$python" \
	-Dcargo_vendor_dir="$rust_vendor" \
	--buildtype=release \
	-Dcldr_data="$cldr" \
	-Dkeyd_service=true \
	-Dlouis_tables="$louis_tables" \
	-Dmathcat_library="$mathcat_library" \
	-Dmathcat_data="$mathcat_data" \
	-Despeak_library="$espeak_lib" \
	-Despeak_data="$espeak_data" \
	-Dicu_lib_dir="$lib_dir" \
	-Dwine_bridge=true \
	"${prebuilt_wine[@]}"
meson compile -C "$builddir"
DESTDIR="$staging" meson install -C "$builddir" --no-rebuild

step "The program's own runtime"
# The build tools were for building: nothing in the installed program imports them.
uv pip uninstall --python "$python" meson meson-python ninja cython >/dev/null 2>&1 || true
mkdir -p "$staging$pkgdir"
cp -a "$pythondir" "$staging$pkgdir/python"
cp -a "$venv" "$staging$pkgdir/venv"
cp -a "$espeak_dir" "$staging$pkgdir/espeak"
cp -a "$louis_prefix" "$staging$pkgdir/liblouis"
cp -a "$mathcat_prefix" "$staging$pkgdir/mathcat"
cp -a "$lib_dir" "$staging$pkgdir/lib"
# NVDA's Windows build writes this beside buildVersion.py; without it the program reports the
# development version, since it runs from a folder that has no git checkout above it.
cat >"$staging$prefix/share/linda/_buildVersion.py" <<EOF
version = "$LINDA_VERSION"
publisher = "Linda"
updateVersionType = "stable"
version_build = 0
EOF

step "Slimming"
stagedpython="$staging$pkgdir/python"
# The interpreter is linked into its own binary and its dependencies name no libpython, so this
# shared copy is a second copy of the whole interpreter (146 MB) that nothing loads.
rm -f \
	"$stagedpython/lib/libpython3.13.so" \
	"$stagedpython/lib/libpython3.13.so.1.0" \
	"$stagedpython/lib/libpython3.so"
# Development files no installation reads, and the parts of the standard library a screen reader
# does not use: together they are most of what the interpreter weighs.
rm -rf \
	"$stagedpython/include" \
	"$stagedpython/share" \
	"$stagedpython/bin/idle3.13" \
	"$stagedpython/bin/pydoc3.13" \
	"$stagedpython/bin/pip3.13" \
	"$stagedpython/bin/python3.13-config" \
	"$stagedpython/lib/tcl9" \
	"$stagedpython/lib/tcl9.0" \
	"$stagedpython/lib/tk9.0" \
	"$stagedpython/lib/libtcl9.0.so" \
	"$stagedpython/lib/libtcl9tk9.0.so" \
	"$stagedpython/lib/itcl4.3.8" \
	"$stagedpython/lib/python3.13/test" \
	"$stagedpython/lib/python3.13/idlelib" \
	"$stagedpython/lib/python3.13/ensurepip" \
	"$stagedpython/lib/python3.13/turtledemo" \
	"$stagedpython/lib/python3.13/tkinter"
# _tkinter's extension module outlives the Tcl and Tk libraries beside the interpreter, and asks
# the loader for two sons that few distributions have: without the module, nothing opens it.
#rm -f "$stagedpython"/lib/python3.13/lib-dynload/_tkinter*.so
# wx's optional modules and the libraries behind them, which Linda imports nowhere: wx.media needs
# GStreamer, wx.glcanvas OpenGL and wx.html2 WebKitGTK, each a large dependency the distributions
# name differently. gui.message on Linux shows an HTML message as text; LINDA_HTML_MESSAGE=webkit,
# the only caller of wx.html2 here, is a development switch a package without the WebView drops.
wxdir="$staging$pkgdir/venv/lib/python3.13/site-packages/wx"
#rm -f \
#	"$wxdir"/_glcanvas.*.so \
#	"$wxdir"/_media.*.so \
#	"$wxdir"/_html2.*.so \
#	"$wxdir"/glcanvas.py "$wxdir"/glcanvas.pyi \
#	"$wxdir"/media.py "$wxdir"/media.pyi \
#	"$wxdir"/html2.py "$wxdir"/html2.pyi \
#	"$wxdir"/libwx_gtk3u_gl-*.so* \
#	"$wxdir"/libwx_gtk3u_media-*.so* \
#	"$wxdir"/libwx_gtk3u_webview-*.so*
# `ui.browseableMessage` and some other functions still use html2, let's try to build with these modules.

# eSpeak NG's headers are for whoever builds against it, and nothing here does.
rm -rf "$staging$pkgdir/espeak/include"
# Debug symbols, which are half of the interpreter's own weight.
find "$staging$pkgdir" -type f \( -name '*.so' -o -name '*.so.*' -o -name 'python3.13' \) \
	-exec strip --strip-unneeded {} + 2>/dev/null || true

step "Checks"
missing() { fail "the install lacks $*"; }
test -x "$staging/usr/bin/linda" || missing "$staging/usr/bin/linda"
# The launcher has to run the environment's interpreter, not whatever the installation leaves it:
if ! grep -qF "$venv/bin/python3.13" "$staging/usr/bin/linda"; then
	echo "error: the launcher does not run $venv/bin/python3.13:" >&2
	sed -n 1,8p "$staging/usr/bin/linda" >&2
	exit 1
fi
test -f "$staging$prefix/share/linda/linda.py" || missing "$staging$prefix/share/linda/linda.py"
test -f "$staging$prefix/share/doc/linda/en/userGuide.html" ||
	missing "$staging$prefix/share/doc/linda/en/userGuide.html"
# The MathCATForC runtime the installation names, with the Rules beside it.
test -f "$staging$mathcat_library" || missing "$staging$mathcat_library"
test -s "$staging$mathcat_data/Rules/prefs.yaml" || missing "$staging$mathcat_data/Rules/prefs.yaml"
# The libraries go where the distribution's libdir points, which on Debian is not /usr/lib.
pkglib="$(dirname "$(find "$staging/usr" -name libpwsink.so -print -quit)")"
[ "$pkglib" != . ] || missing "the native libraries, under $staging/usr"
for name in libnvdaVbuf.so libbre_vbuf.so; do
	test -f "$pkglib/$name" || missing "$pkglib/$name"
done
test -x "$staging/usr/libexec/linda/linda-keyd" || missing "$staging/usr/libexec/linda/linda-keyd"
# -Dkeyd_service=true, so a Wayland session has the helper's unit to start.
test -f "$staging/usr/lib/systemd/system/linda-keyd.service" ||
	missing "$staging/usr/lib/systemd/system/linda-keyd.service"
test -f "$staging$prefix/share/polkit-1/actions/io.github.mudb0y.linda.keyd.policy" ||
	missing "$staging$prefix/share/polkit-1/actions/io.github.mudb0y.linda.keyd.policy"
# Which the package's postinstall loads, where SELinux is enforcing.
test -f "$staging$prefix/share/selinux/packages/linda-keyd.cil" ||
	missing "$staging$prefix/share/selinux/packages/linda-keyd.cil"
# The Wine bridge: the cross-compiled PE binaries the program stages into a Wine prefix, without
# which a Windows application under Wine or Proton has no accessibility at all. A build image
# without the cross-compiler would leave them out and still produce a package that starts, so the
# names are checked rather than the option that asked for them.
for name in linda_wine_bridge64.exe linda_wine_helper32.exe linda_hook64.dll linda_hook32.dll \
	linda_browse64.dll linda_browse32.dll linda_ncalrpc_host64.exe linda_ncalrpc_host32.exe \
	nvdaControllerClient64.dll nvdaControllerClient32.dll; do
	[ -n "$(find "$staging/usr" -name "$name" -print -quit)" ] || missing "the Wine bridge's $name"
done
# The environment as the package will have it: every import the program makes, and each carried
# library opened the way the program opens it.
LD_LIBRARY_PATH="$lib_dir${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
	"$staging$venv/bin/python3.13" .github/packaging/smoke.py \
		--source "$staging$prefix/share/linda" --root "$staging"

step "nfpm"
mkdir -p dist
formats=("$format")
if [ "$format" = all ]; then
	formats=(deb rpm)
fi
for each in "${formats[@]}"; do
	LINDA_VERSION="$LINDA_VERSION" LINDA_STAGING="$staging" nfpm pkg \
		--config .github/packaging/linda.yaml \
		--packager "$each" \
		--target "dist/"
done
ls -l dist/

for each in "${formats[@]}"; do
	case "$each" in
	deb)
		dpkg-deb --info dist/*.deb
		# grep reads to the end rather than stopping at the match, or pipefail would read dpkg-deb's
		# SIGPIPE as a failure.
		dpkg-deb --contents dist/*.deb | grep -E ' ./usr/share/linda/linda\.py$' >/dev/null
		# The helper's set-up, which the maintainer scripts, not the contents, carry.
		dpkg-deb --ctrl-tarfile dist/*.deb | tar -t | grep -x './postinst' >/dev/null
		;;
	rpm)
		rpm -qip dist/*.rpm
		rpm -qlp dist/*.rpm | grep -x '/usr/share/linda/linda.py' >/dev/null
		rpm -qp --scripts dist/*.rpm | grep -F 'semodule -i' >/dev/null
		;;
	esac
done

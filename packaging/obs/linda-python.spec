# The distribution's wxWidgets 3.2 does not expose wx.ListCtrl rows to AT-SPI.
%define private_dir %{_libdir}/linda/python
%global __provides_exclude_from ^%{private_dir}/.*
%global __requires_exclude ^libwx_.*

Name:           linda-python
Version:        4.3.2
Release:        0
Summary:        Private Python modules for the Linda screen reader
License:        (LGPL-2.0-or-later WITH WxWindows-exception-3.1) AND Apache-2.0
URL:            https://wxpython.org/
Source0:        https://files.pythonhosted.org/packages/source/w/wxpython/wxpython-%{version}.tar.gz
Source1:        https://files.pythonhosted.org/packages/source/d/detect-secrets/detect_secrets-1.5.0.tar.gz
BuildRequires:  gcc-c++
BuildRequires:  gettext-tools
BuildRequires:  glu-devel
BuildRequires:  gstreamer-plugins-base-devel
BuildRequires:  gtk3-devel
BuildRequires:  libSM-devel
BuildRequires:  libXinerama-devel
BuildRequires:  libXtst-devel
BuildRequires:  libXxf86vm-devel
BuildRequires:  libexpat-devel
BuildRequires:  libgbm-devel
BuildRequires:  libglvnd-devel
BuildRequires:  libjpeg8-devel
BuildRequires:  libnotify-devel
BuildRequires:  libpng16-devel
BuildRequires:  libtiff-devel
BuildRequires:  libwebp-devel
BuildRequires:  make
BuildRequires:  pcre2-devel
BuildRequires:  pkg-config
BuildRequires:  python313-Cython
BuildRequires:  python313-devel
BuildRequires:  python313-numpy
BuildRequires:  python313-Pillow
BuildRequires:  python313-PyYAML
BuildRequires:  python313-requests
BuildRequires:  python313-setuptools
BuildRequires:  python313-six
BuildRequires:  sdl2-compat-devel
BuildRequires:  wayland-devel
BuildRequires:  wayland-protocols-devel
BuildRequires:  webkitgtk3-devel
BuildRequires:  which
BuildRequires:  xvfb-run
Requires:       python313-numpy
Requires:       python313-Pillow
Requires:       python313-PyYAML
Requires:       python313-requests
Requires:       python313-six

%description
These modules provide accessible GTK list controls and log redaction.
Only Linda adds this directory to Python's search path.

%prep
%setup -q -n wxpython-%{version} -a 1

%build
export CFLAGS="%{optflags}" CXXFLAGS="%{optflags}"
# Linda sets the icon before creating its menu. wxWidgets' AppIndicator
# backend dereferences the missing menu in SetIcon. Use GTK's status icon.
export DEFAULT_wxUSE_APPINDICATOR=no
python3.13 build.py --jobs=%{_smp_build_ncpus} --gtk3 build

%install
mkdir -p %{buildroot}%{private_dir}
cp -a wx detect_secrets-1.5.0/detect_secrets %{buildroot}%{private_dir}/
# Ship the runtime sonames. The Python files are imported, never executed as scripts.
rm %{buildroot}%{private_dir}/wx/libwx_*.so
rm -r %{buildroot}%{private_dir}/wx/include %{buildroot}%{private_dir}/wx/py/tests
# Empty compatibility stub, unused by the bundled pubsub implementation.
rm %{buildroot}%{private_dir}/wx/lib/pubsub/core/itopicdefnprovider.py
rm %{buildroot}%{private_dir}/wx/svg/_nanosvg.{c,pxd,pyx}
find %{buildroot}%{private_dir} -name '*.py' -exec chmod 0644 {} + -exec sed -i '1{/^#!/d;}' {} +
find %{buildroot}%{private_dir} -name __pycache__ -type d -prune -exec rm -r {} +

%check
cd /
PYTHONPATH=%{buildroot}%{private_dir} xvfb-run -a python3.13 -B - <<'PYTHON'
import wx, wx.html2, wx.adv, wx.grid, wx.stc
from detect_secrets.core.scan import scan_line
from detect_secrets.settings import default_settings
assert wx.VERSION[:3] >= (4, 3, 2)
app = wx.App(False)
tray = wx.adv.TaskBarIcon()
assert tray.SetIcon(wx.BitmapBundle.FromBitmap(wx.Bitmap(16, 16)), "Linda")
tray.RemoveIcon()
tray.Destroy()
PYTHON

%files
%license LICENSE.txt detect_secrets-1.5.0/LICENSE
%dir %{_libdir}/linda
%{private_dir}

%changelog
* Mon Dec 14 2026 Linda contributors
- Package wxPython and detect-secrets for Linda.

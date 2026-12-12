# Linda's build on Linux. NVDA's own build, for Windows, was SCons, whose files this tree has
# deleted. The program goes to DATADIR/linda/source as NVDA's Python tree, kept whole and private:
# its locale folders hold dictionaries and gestures beside the catalogues, and its top-level modules
# are called config, api and speech. Where the native pieces are is written into that tree, in
# linuxPlatform/installPaths.py.
project('linda',
  meson_version: '>=1.4.0',
  license: 'GPL-2.0-or-later',
  default_options: ['buildtype=release', 'warning_level=1'],
)

fs = import('fs')
pymod = import('python')

src = meson.project_source_root()
prefix = get_option('prefix')
pkglibdir = prefix / get_option('libdir') / 'linda'
pkglibexecdir = prefix / get_option('libexecdir') / 'linda'
appdir = prefix / get_option('datadir') / 'linda'
docsdir = prefix / get_option('datadir') / 'doc' / 'linda'
localedir = prefix / get_option('localedir')
libraries = ['libnvdaVbuf.so', 'libpwsink.so', 'libbre_vbuf.so']
# The key capture helper runs as a system service independently of the screen reader.
helper = 'linda-keyd'

if get_option('program')
  python = pymod.find_installation('python3')
  if not python.language_version().version_compare('>=3.13')
    error('Linda requires Python 3.13 or newer; @0@ is Python @1@'.format(
      python.full_path(), python.language_version(),
    ))
  endif
else
  python = pymod.find_installation()
endif

# The native libraries: NVDA's virtual buffer storage, and the engine's PipeWire sink and document
# renderer; and the engine's key capture helper.
prebuilt = get_option('prebuilt_libraries')
native_targets = []
if prebuilt != ''
  foreach name : libraries
    if not fs.is_file(prebuilt / name)
      error('-Dprebuilt_libraries names @0@, which holds no @1@'.format(prebuilt, name))
    endif
    install_data(prebuilt / name, install_dir: pkglibdir, install_mode: 'rwxr-xr-x', install_tag: 'runtime')
  endforeach
  helper_dir = get_option('prebuilt_helpers')
  keyd_path = (helper_dir == '' ? prebuilt : helper_dir) / helper
  if not fs.is_file(keyd_path)
    error('No prebuilt key capture helper at @0@'.format(keyd_path))
  endif
  install_data(keyd_path, install_dir: pkglibexecdir, install_mode: 'rwxr-xr-x', install_tag: 'keyd')
else
  add_languages('cpp', native: false, required: true)
  dependency('libpipewire-0.3')
  cargo = find_program('cargo')
  subdir('engine')

  # Virtual buffer storage with the C interface in engine/vbuf. compat/ comes first on the
  # include path, so that its log.h stands in for common/log.h.
  vbuf = shared_library('nvdaVbuf',
    'engine/vbuf/vbufBase/storage.cpp',
    'engine/vbuf/vbufBase/utils.cpp',
    'engine/vbuf/vbufLinux.cpp',
    include_directories: include_directories('engine/vbuf/compat', 'engine/vbuf', 'engine/vbuf/vbufBase'),
    implicit_include_directories: false,
    override_options: ['cpp_std=c++20'],
    cpp_args: [
      '-DNDEBUG',
      '-Wno-sign-compare',
      '-Wno-unused-variable',
      '-Wno-unused-but-set-variable',
      '-Wno-delete-non-virtual-dtor',
    ],
    install: true,
    install_dir: pkglibdir,
  )

  vendor = get_option('cargo_vendor_dir')
  vendor_args = vendor == '' ? [] : ['--vendor-dir', vendor]
  cargo_target = meson.current_build_dir() / 'cargo-target'
  engine = custom_target('engine',
    output: ['libpwsink.so', 'libbre_vbuf.so', helper],
    command: [python, src / 'tools' / 'cargo-libraries', vendor_args, cargo, cargo_target, '@OUTDIR@'],
    console: true,
    depend_files: cargo_sources,
    build_by_default: true,
    install: true,
    install_dir: [pkglibdir, pkglibdir, pkglibexecdir],
    install_tag: ['runtime', 'runtime', 'keyd'],
    install_mode: 'rwxr-xr-x',
  )
  native_targets = [vbuf, engine]
  keyd_path = engine[2].full_path()
  test('engine core', python,
    args: [src / 'tools' / 'cargo-libraries', '--test', vendor_args, cargo.full_path(), cargo_target],
    suite: 'engine',
    timeout: 1800,
  )
  pwmon = custom_target('pwmon',
    output: 'pwmon',
    command: [
      python, src / 'tools' / 'cargo-libraries',
      '--pwmon', vendor_args, cargo, cargo_target, '@OUTDIR@',
    ],
    console: true,
    depend_files: cargo_sources,
    depends: engine,
    build_by_default: get_option('program') and fs.is_file(src / 'tests/linux/rig'),
  )
endif

wine_dir = pkglibdir / 'wine'
wine_dev_dir = ''
wine_bin_files = [
  'nvdaControllerClient64.dll',
  'nvdaControllerClient32.dll',
  'linda_ncalrpc_host64.exe',
  'linda_ncalrpc_host32.exe',
  'linda_wine_bridge64.exe',
  'linda_wine_helper32.exe',
  'linda_hook64.dll',
  'linda_hook32.dll',
  'linda_browse64.dll',
  'linda_browse32.dll',
]
if get_option('wine_bridge')
  prebuilt_wine = get_option('prebuilt_wine')
  if prebuilt_wine != ''
    wine_dev_dir = prebuilt_wine
    foreach name : wine_bin_files
      if not fs.is_file(prebuilt_wine / 'bin' / name)
        error('-Dprebuilt_wine names @0@, which holds no bin/@1@'.format(prebuilt_wine, name))
      endif
      install_data(prebuilt_wine / 'bin' / name,
        install_dir: wine_dir / 'bin', install_mode: 'rwxr-xr-x', install_tag: 'wine',
      )
    endforeach
    foreach archdir : ['bin64', 'bin32']
      if not fs.is_file(prebuilt_wine / archdir / 'nvdaControllerClient.dll')
        error('-Dprebuilt_wine names @0@, which holds no @1@/nvdaControllerClient.dll'.format(prebuilt_wine, archdir))
      endif
      install_data(
        prebuilt_wine / archdir / 'nvdaControllerClient.dll',
        install_dir: wine_dir / archdir,
        install_mode: 'rwxr-xr-x',
        install_tag: 'wine',
      )
    endforeach
  else
    make = find_program('make')
    find_program('x86_64-w64-mingw32-gcc')
    find_program('i686-w64-mingw32-gcc')
    find_program('widl')
    wine_dev_dir = meson.current_build_dir() / 'wine'
    subdir('wine')
    native_targets += wine_target
  endif
endif

if get_option('keyd_service')
  # Where systemd looks whatever the library directory, as its own packages install.
  systemd_lib = prefix / 'lib'
  configure_file(
    input: 'linux/keyd/linda-keyd.service.in',
    output: 'linda-keyd.service',
    configuration: {'KEYD': pkglibexecdir / helper},
    install: true,
    install_dir: systemd_lib / 'systemd' / 'system',
  )
  install_data('linux/keyd/linda-keyd.sysusers',
    rename: 'linda-keyd.conf',
    install_dir: systemd_lib / 'sysusers.d',
  )
  install_data('linux/keyd/linda-keyd.modules-load',
    rename: 'linda-keyd.conf',
    install_dir: systemd_lib / 'modules-load.d',
  )
  install_data('linux/keyd/io.github.mudb0y.linda.keyd.policy',
    install_dir: get_option('datadir') / 'polkit-1' / 'actions',
  )
  install_data('linux/keyd/linda-keyd.cil',
    install_dir: get_option('datadir') / 'selinux' / 'packages',
  )
endif

if get_option('program')
  # What the Linux side imports beyond the standard library, and the GObject typelibs it asks for.
  # The last five are the Markdown extensions md2html builds the user guide with.
  modules = [
    'bleak', 'configobj', 'cryptography', 'detect_secrets', 'fast_diff_match_patch', 'fuzzysearch',
    'gi', 'louis', 'lxml', 'markdown', 'nh3', 'pyphen', 'regex', 'requests', 'schedule',
    'serial', 'url_normalize', 'wx', 'xkbcommon', 'Xlib',
    'l2m4m', 'markdown_link_attr_modifier', 'mdx_gh_links', 'mdx_truly_sane_lists', 'pymdownx',
  ]
  typelibs = ['Atspi:2.0', 'Gdk:3.0', 'GdkX11:3.0', 'Gtk:3.0']
  # What it imports where it is there, and does without where it is not: pywayland reads the keymap a
  # Wayland compositor gives its clients, and without it a Wayland session's keys are read in the layout
  # the desktop's settings name.
  optional_modules = ['pywayland']
  module_probe = '''
import importlib
import sys

modules, typelibs = sys.argv[1].split(), sys.argv[2].split()
missing = []
for name in modules:
    try:
        importlib.import_module(name)
    except Exception as error:
        missing.append(f"the Python module {name} ({error})")
if "gi" in sys.modules:
    import gi

    for typelib in typelibs:
        namespace, version = typelib.split(":")
        try:
            gi.require_version(namespace, version)
        except ValueError:
            missing.append(f"the GObject typelib {namespace} {version}")
print("; ".join(missing))
'''
  probe = run_command(python, '-c', module_probe, ' '.join(modules), ' '.join(typelibs), check: true)
  if probe.stdout().strip() != ''
    error('@0@ lacks @1@'.format(python.full_path(), probe.stdout().strip()))
  endif
  optional_probe = run_command(python, '-c', module_probe, ' '.join(optional_modules), '', check: true)
  if optional_probe.stdout().strip() != ''
    warning('@0@ lacks @1@, so in a Wayland session keys are read in the layout the desktop\'s settings name, not in the keymap the compositor compiled'.format(python.full_path(), optional_probe.stdout().strip()))
  endif

  dependency('atspi-2')
  icu = dependency('icu-uc')
  louis = dependency('liblouis')
  msgfmt = find_program('msgfmt')

  # NVDA's CLDR dictionaries: copied from nvda-cldr's generated tree, as NVDA ships them, or generated
  # by tools/cldrDictionaries.py from the CLDR data the distribution packages.
  cldr = get_option('cldr_data')
  cldr_annotations = get_option('cldr_annotations')
  if cldr != ''
    if not fs.is_dir(cldr / 'locale')
      error('-Dcldr_data names @0@, which is not a checkout of nvaccess/nvda-cldr\'s main-out branch: it holds no locale/LANG/cldr.dic'.format(cldr))
    endif
  elif not (fs.is_dir(cldr_annotations / 'annotations') and fs.is_dir(cldr_annotations / 'annotationsDerived'))
    error('@0@ holds no CLDR annotations to generate the symbol dictionaries from; install them (Debian\'s unicode-cldr-core, Fedora\'s cldr-emoji-annotation, Arch\'s unicode-cldr) and name their common directory with -Dcldr_annotations, or name a checkout of nvaccess/nvda-cldr\'s main-out branch with -Dcldr_data'.format(cldr_annotations))
  endif
  subdir('linux/cldr')

  tables = get_option('louis_tables')
  if tables == ''
    tables = louis.get_variable(pkgconfig: 'tablesdir')
  endif
  if not fs.is_file(tables / 'en-us-g2.ctb')
    error('@0@ holds no liblouis tables; name them with -Dlouis_tables'.format(tables))
  endif

  espeak_library = get_option('espeak_library')
  espeak_data = get_option('espeak_data')
  if espeak_library == ''
    espeak = dependency('espeak-ng', required: false)
    if not espeak.found()
      error('eSpeak NG was not found by pkg-config as espeak-ng; install its development files, or name a library with -Despeak_library and its data with -Despeak_data')
    endif
    warning('eSpeak NG is the system\'s @0@, which no test run has proven; Linda is tested with the fork NVDA pins'.format(espeak.version()))
    espeak_library = 'libespeak-ng.so.1'
    if espeak_data == ''
      # Debian keeps the data under the multiarch library directory, others under share.
      foreach candidate : [
        espeak.get_variable(pkgconfig: 'libdir') / 'espeak-ng-data',
        espeak.get_variable(pkgconfig: 'prefix') / 'share' / 'espeak-ng-data',
      ]
        if espeak_data == '' and fs.is_dir(candidate / 'voices' / '!v')
          espeak_data = candidate
        endif
      endforeach
    endif
  elif not fs.is_file(espeak_library)
    error('-Despeak_library names @0@, which is not a file'.format(espeak_library))
  endif
  if espeak_data == '' or not fs.is_dir(espeak_data / 'voices' / '!v')
    error('no espeak-ng-data directory was found for eSpeak NG; name it with -Despeak_data')
  endif

  icu_major = icu.version().split('.')[0]
  # Named only by a build that brings its own ICU, and then the launcher puts it on the loader's
  # search path, which is how libicuuc finds the data library beside it.
  bundled_icu_dir = get_option('icu_lib_dir')
  icu_lib_dir = bundled_icu_dir
  if icu_lib_dir == ''
    icu_lib_dir = icu.get_variable(pkgconfig: 'libdir')
  endif
  if not fs.is_file(icu_lib_dir / 'libicuuc.so.' + icu_major)
    error('@0@ holds no libicuuc.so.@1@; name the directory that does with -Dicu_lib_dir'.format(icu_lib_dir, icu_major))
  endif

  openevv = get_option('openevv_driver')
  if openevv != '' and not fs.is_file(openevv / 'openevv.py')
    error('-Dopenevv_driver names @0@, which holds no openevv.py'.format(openevv))
  endif

  install_config = configuration_data({
    'ESPEAK_LIB': espeak_library,
    'ESPEAK_DATA_DIR': espeak_data,
    'ICU_LIB_DIR': icu_lib_dir,
    'ICU_VERSION_MAJOR': icu_major,
    'OPENEVV_DRIVER_DIR': openevv,
    'LOUIS_TABLES_DIR': tables,
  })
  install_config.set_quoted('LIB_DIR', pkglibdir)
  install_config.set_quoted('DATA_DIR', appdir)
  install_config.set_quoted('DOC_DIR', docsdir)
  install_config.set_quoted('LOCALE_DIR', localedir)
  install_config.set_quoted('CLDR_DIR', cldr_install_dir)
  install_config.set_quoted('BINDIR', prefix / get_option('bindir'))
  if get_option('wine_bridge')
    install_config.set_quoted('WINE_DIR', wine_dir)
  else
    install_config.set('WINE_DIR', 'None')
  endif
  configure_file(
    input: 'linux/installPaths.py.in',
    output: 'installPaths.py',
    configuration: install_config,
    install_dir: appdir / 'linuxPlatform',
    install_tag: 'runtime',
  )

  # The user guide, the commands quick reference and the change log go beside the program's folder,
  # where NVDA looks for them when it runs from source.
  docs = meson.current_build_dir() / 'user_docs'
  built_artefacts = custom_target('artefacts',
    output: 'artefacts.stamp',
    command: [
      python, '-B', src / 'tools' / 'build-artifacts',
      '--docs-out', docs,
      '--doc-languages', get_option('doc_languages'),
      '--stamp', '@OUTPUT@',
    ],
    build_always_stale: true,
    build_by_default: true,
  )
  subdir('source')
  install_data('linux/testHooks.py', install_dir: appdir / 'linuxPlatform', install_tag: 'runtime')
  meson.add_install_script(python, src / 'tools' / 'install-tree', docsdir, docs,
    install_tag: 'runtime',
  )

  subdir('linux/devenv')

  if fs.is_file(src / 'tests/linux/test_applicationResources.py')
    test('application resources', python,
      args: ['-I', '-B', files('tests/linux/test_applicationResources.py')],
      suite: 'portable',
    )
  endif

  if fs.is_file(src / 'tests/linux/test_installPlan.py')
    meson_cli = find_program('meson', required: false)
    if meson_cli.found()
      test('staged installation', python,
        args: ['-I', '-B', files('tests/linux/test_installPlan.py'), meson_cli.full_path(), meson.current_build_dir()],
        depends: [built_artefacts] + native_targets + catalogues + cldr_targets,
        suite: 'packaging',
        is_parallel: false,
      )
    endif
  endif

  # Use the same build paths for Meson tests and interactive development.
  louis_lib_dir = louis.get_variable(pkgconfig: 'libdir')
  build_env = environment({
    'LINDA_TEST_APP_DIR': src / 'source',
    'LINDA_BUILD_CONFIG_DIR': meson.current_build_dir(),
    'LINDA_DATA_DIRS': (src / 'source') + ':' + src,
    'LINDA_LOCALE_DIR': meson.current_build_dir() / 'source' / 'locale',
    'LINDA_CLDR_DIR': cldr_build_dir,
    'LINDA_DOC_DIR': docs,
    'LINDA_RIG_PYTHON': python.full_path(),
    'LINDA_TEST_KEYD': keyd_path,
    'LINDA_LIB_DIR': prebuilt == '' ? meson.current_build_dir() : prebuilt,
    'LINDA_ESPEAK_LIB': espeak_library,
    'LINDA_ESPEAK_DATA_DIR': espeak_data,
    'LINDA_ICU_LIB_DIR': icu_lib_dir,
    'LINDA_ICU_VERSION_MAJOR': icu_major,
    'LINDA_OPENEVV_DRIVER_DIR': openevv,
    'LINDA_NVDA_CLDR_DIR': cldr,
    'LINDA_CLDR_ANNOTATIONS_DIR': cldr == '' ? cldr_annotations : '',
    'LINDA_LOUIS_TABLES_DIR': tables,
    'LINDA_LIBLOUIS_VERSION': louis.version(),
    'LINDA_LOUIS_LIB_DIR': louis_lib_dir,
  })
  # Name each library too: the per-library variables win over LINDA_LIB_DIR, and the Nix dev shell
  # exports them for its own build, which would otherwise be loaded in place of this one.
  lib_dir = prebuilt == '' ? meson.current_build_dir() : prebuilt
  build_env.set('LINDA_VBUF_LIB', lib_dir / 'libnvdaVbuf.so')
  build_env.set('LINDA_VBUF_ENGINE', lib_dir / 'libbre_vbuf.so')
  build_env.set('LINDA_PWSINK_LIB', lib_dir / 'libpwsink.so')
  if wine_dev_dir != ''
    build_env.set('LINDA_WINE_DIR', wine_dev_dir)
  endif
  if prebuilt == ''
    build_env.set('LINDA_PWMON', pwmon.full_path())
  endif
  python_bin = fs.parent(python.full_path())
  build_env.prepend('PATH', [dev_bin_dir, python_bin])
  build_env.prepend('LD_LIBRARY_PATH', louis_lib_dir)
  meson.add_devenv(build_env)

  rig = find_program('tests/linux/rig', required: get_option('rig_tests'))
  if rig.found()
    # Tests rebuild processes, launch private desktops and check timing in those sessions.
    test('Python unit tests', rig,
      args: [python.full_path(), files('tests/linux/rununittests.py')], env: build_env,
      depends: [built_artefacts] + native_targets + catalogues + cldr_targets, workdir: src, suite: 'linux-unit',
      is_parallel: false, timeout: 300,
    )
    has_pytest = run_command(python, '-c', 'import pytest', check: false).returncode() == 0
    if has_pytest
      test('Linux harness', rig,
        args: [python.full_path(), '-m', 'pytest', '-q', files('tests/linux/test_harness.py')],
        env: build_env, depends: [built_artefacts] + native_targets + catalogues + cldr_targets,
        workdir: src, suite: 'linux-rig', is_parallel: false, timeout: 300,
      )
      if prebuilt == ''
        test('PipeWire playback', rig,
          args: [python.full_path(), '-m', 'pytest', '-q', 'tests/linux/test_pipewireSink.py::test_everyFormatIsHeardAtItsLevel'],
          env: build_env, depends: [built_artefacts, pwmon] + native_targets + catalogues + cldr_targets,
          workdir: src, suite: 'linux-audio', is_parallel: false, timeout: 180,
        )
      endif
    endif
  endif

  # NVDA's View licence item reads it from beside the program's folder when it runs from source,
  # which on Linux it always does.
  install_data('copying.txt', install_dir: get_option('datadir') / 'linda')
  install_data('copying.txt', install_dir: get_option('datadir') / 'licenses' / 'linda')
  install_data('linux/linda.desktop', install_dir: get_option('datadir') / 'applications')
  install_data('linux/linda-mime.xml', install_dir: get_option('datadir') / 'mime' / 'packages')
  install_data('linux/io.github.mudb0y.linda.metainfo.xml', install_dir: get_option('datadir') / 'metainfo')
  install_man('linux/linda.1', 'linux/linda-say.1')

  configure_file(
    input: 'linux/launcher.in',
    output: 'linda',
    configuration: {
      'PYTHON': fs.read('linux/installed-python').strip(),
      'APPDIR': appdir,
      'ICU_LIB_DIR': bundled_icu_dir,
    },
    install: true,
    install_dir: get_option('bindir'),
    install_mode: 'rwxr-xr-x',
  )
endif

ruff = find_program('ruff', required: false)
if ruff.found()
  # As the dev shell checks the tree, with the scripts in tools/, which have no .py suffix.
  tools = ['tools/build-artifacts', 'tools/cargo-libraries', 'tools/install-tree']
  if fs.is_file(src / 'tests/linux/rig-build-mounts')
    tools += ['tests/linux/rig-build-mounts']
  endif
  test('ruff check', ruff, args: ['check', '--no-cache', '.', tools], workdir: src, suite: 'lint')
  test('ruff format', ruff, args: ['format', '--check', '--no-cache', '.', tools], workdir: src, suite: 'lint')
endif
desktop_file_validate = find_program('desktop-file-validate', required: false)
if desktop_file_validate.found()
  test('desktop entry', desktop_file_validate, args: [files('linux/linda.desktop')], suite: 'files')
endif
appstreamcli = find_program('appstreamcli', required: false)
if appstreamcli.found()
  test('metainfo', appstreamcli,
    args: ['validate', '--no-net', '--explain', files('linux/io.github.mudb0y.linda.metainfo.xml')],
    suite: 'files',
  )
endif

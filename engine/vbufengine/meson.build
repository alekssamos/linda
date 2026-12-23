vbuf_deps = [mirror_dep, dependency('threads'), dependency('nlohmann_json')]
vbuf_core = static_library('vbuf-engine-core',
  'named.cpp', 'walk.cpp', 'render.cpp', 'engine.cpp', 'transport.cpp',
  'document.cpp', 'reconcile.cpp',
  dependencies: vbuf_deps,
  override_options: ['cpp_std=c++20'],
  gnu_symbol_visibility: 'hidden',
  pic: true,
)
vbuf_map = meson.current_source_dir() / 'vbuf.map'
vbuf_engine = shared_library('bre_vbuf', 'abi.cpp',
  link_with: vbuf_core,
  dependencies: vbuf_deps,
  override_options: ['cpp_std=c++20'],
  link_args: ['-Wl,--version-script=' + vbuf_map],
  link_depends: vbuf_map,
  install: true,
  install_dir: pkglibdir,
  install_tag: 'runtime',
)
vbuf_tests = executable('vbuf-engine-tests', 'tests.cpp', 'abi.cpp',
  link_with: vbuf_core,
  dependencies: vbuf_deps,
  override_options: ['cpp_std=c++20'],
  cpp_args: ['-UNDEBUG'],
  build_by_default: false,
)
test('Virtual buffer engine', vbuf_tests, suite: 'engine')
if find_program('dbus-daemon', required: false).found()
  vbuf_transport_tests = executable('vbuf-transport-tests', 'transportTests.cpp', 'abi.cpp',
    link_with: vbuf_core,
    dependencies: vbuf_deps,
    override_options: ['cpp_std=c++20'],
    cpp_args: ['-UNDEBUG'],
    build_by_default: false,
  )
  test('Virtual buffer private bus', vbuf_transport_tests,
    suite: 'engine', timeout: 60, is_parallel: false)
endif

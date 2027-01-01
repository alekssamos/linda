pipewire = dependency('libpipewire-0.3', version: '>=0.3.50')
sink_deps = [pipewire, dependency('glib-2.0'), dependency('threads')]
sink_core = static_library('pwsink-core', 'format.cpp', 'stream.cpp', 'link.cpp', 'engine.cpp',
  dependencies: sink_deps,
  override_options: ['cpp_std=c++20'],
  pic: true,
)
sink_map = meson.current_source_dir() / 'pwsink.map'
pwsink = shared_library('pwsink', 'api.cpp',
  link_with: sink_core,
  dependencies: sink_deps,
  override_options: ['cpp_std=c++20'],
  link_args: ['-Wl,--version-script=' + sink_map],
  link_depends: sink_map,
  install: true,
  install_dir: pkglibdir,
  install_tag: 'runtime',
)
pwmon = executable('pwmon', 'pwmon.cpp',
  dependencies: pipewire,
  override_options: ['cpp_std=c++20'],
  build_by_default: get_option('program') and fs.is_file(src / 'tests/linux/rig'),
)
sink_tests = executable('pwsink-tests', 'tests.cpp',
  link_with: sink_core,
  dependencies: sink_deps,
  override_options: ['cpp_std=c++20'],
  cpp_args: ['-UNDEBUG'],
  build_by_default: false,
)
test('PipeWire sink core', sink_tests, suite: 'engine')

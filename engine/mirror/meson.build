mirror_deps = [dependency('gio-unix-2.0'), dependency('threads')]
mirror_lib = static_library(
  'linda-mirror',
  'app.cpp',
  'client.cpp',
  'privatePeer.cpp',
  'decode.cpp',
  'discovery.cpp',
  'x11.cpp',
  'tree.cpp',
  'fetch.cpp',
  'maintain.cpp',
  dependencies: mirror_deps,
  pic: true,
  gnu_symbol_visibility: 'hidden',
  override_options: ['cpp_std=c++20'],
)
mirror_dep = declare_dependency(
  include_directories: include_directories('.'),
  dependencies: mirror_deps,
  link_with: mirror_lib,
)

mirror_tests = executable(
  'mirror-tests',
  'tests/main.cpp',
  'tests/transport.cpp',
  'tests/codec.cpp',
  'tests/tree.cpp',
  dependencies: mirror_dep,
  override_options: ['cpp_std=c++20'],
  build_by_default: false,
)
test('AT-SPI mirror', mirror_tests, args: ['--unit'], suite: 'engine')
mirror_rig = find_program(src / 'tests/linux/rig', required: get_option('rig_tests'))
if mirror_rig.found()
  test('AT-SPI mirror private peers', mirror_rig,
    args: [mirror_tests.full_path()],
    depends: mirror_tests,
    workdir: src,
    suite: 'engine',
    timeout: 60,
    is_parallel: false,
  )
endif

keyd_deps = [dependency('dbus-1'), dependency('libevdev'), dependency('threads')]
keyd_core = static_library('keyd-core',
  'bus.cpp', 'common.cpp', 'core.cpp', 'evdev.cpp', 'protocol.cpp', 'server.cpp',
  'session.cpp', 'watchdog.cpp',
  dependencies: keyd_deps,
  override_options: ['cpp_std=c++20'],
)
keyd = executable('linda-keyd', 'main.cpp',
  dependencies: keyd_deps,
  link_with: keyd_core,
  override_options: ['cpp_std=c++20'],
  install: true,
  install_dir: pkglibexecdir,
  install_tag: 'keyd',
)
keyd_tests = executable('keyd-tests',
  'tests.cpp', 'coreTests.cpp', 'lossTests.cpp', 'systemTests.cpp', 'serverTests.cpp',
  dependencies: keyd_deps,
  link_with: keyd_core,
  override_options: ['cpp_std=c++20'],
  cpp_args: ['-UNDEBUG'],
  build_by_default: false,
)
test('Key capture helper', keyd_tests, suite: 'engine', timeout: 60)
test('Key capture loss recovery', keyd_tests, args: ['--loss'], suite: 'engine', timeout: 180)

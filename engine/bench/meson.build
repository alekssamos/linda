bench_deps = [mirror_dep, dependency('threads'), dependency('nlohmann_json')]
bench_core = static_library('linda-bench-core',
  'bench.cpp', 'procstat.cpp', 'report.cpp', 'repairs.cpp',
  dependencies: bench_deps,
  override_options: ['cpp_std=c++20'],
  build_by_default: get_option('program') and fs.is_file(src / 'tests/linux/rig'),
)
bench = executable('linda-bench', 'main.cpp', 'fetchcmd.cpp', 'mirrorcmd.cpp',
  link_with: bench_core,
  dependencies: bench_deps,
  override_options: ['cpp_std=c++20'],
  build_by_default: get_option('program') and fs.is_file(src / 'tests/linux/rig'),
)
bench_tests = executable('bench-tests', 'tests/bench.cpp', 'tests/commands.cpp', '../mirror/tests/transport.cpp',
  link_with: bench_core,
  dependencies: bench_deps,
  override_options: ['cpp_std=c++20'],
  build_by_default: false,
)
test('Benchmark guard', bench_tests, args: ['--guard', bench.full_path()], depends: bench, suite: 'engine')
if mirror_rig.found()
  test('Benchmark repair loop', mirror_rig,
    args: [bench_tests.full_path(), bench.full_path()],
    depends: [bench_tests, bench],
    workdir: src,
    suite: 'engine',
    timeout: 60,
    is_parallel: false,
  )
endif

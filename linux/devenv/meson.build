dev_bin_dir = meson.current_build_dir()
configure_file(
  input: '../launcher.in',
  output: 'linda',
  configuration: {'PYTHON': python.full_path(), 'APPDIR': src / 'source', 'ICU_LIB_DIR': bundled_icu_dir},
)

# Make produces the PE executables and libraries in this build subdirectory.
wine_target = custom_target('wine-bridge',
  output: wine_bin_files,
  command: [make, '-C', src / 'wine', 'BUILD_DIR=' + wine_dev_dir, 'all'],
  depend_files: wine_sources,
  console: true,
  install: true,
  install_dir: wine_dir / 'bin',
  install_mode: 'rwxr-xr-x',
  install_tag: 'wine',
)
# The controller aliases contain the same PE files under architecture-specific names.
foreach arch : ['64', '32']
  install_symlink('nvdaControllerClient.dll',
    pointing_to: '../bin/nvdaControllerClient' + arch + '.dll',
    install_dir: wine_dir / ('bin' + arch),
    install_tag: 'wine',
  )
endforeach

cldr_install_dir = appdir / 'cldr'
cldr_targets = []
cldr_tool = files('../../tools/cldrDictionaries.py')
cldr_inventory = run_command(
  python, '-B', cldr_tool, '--inventory',
  src / 'source' / 'locale',
  cldr == '' ? '--cldr-common' : '--prebuilt',
  cldr == '' ? cldr_annotations : cldr / 'locale',
  check: true,
).stdout().strip().split('\n')

foreach entry : cldr_inventory
  fields = entry.split('\t')
  language = fields[0]
  output = language + '.dic'
  if cldr == ''
    inputs = []
    foreach index : range(1, fields.length())
      inputs += files(fields[index])
    endforeach
    cldr_targets += custom_target('cldr-' + language,
      input: inputs,
      output: output,
      command: [python, '-B', cldr_tool, '--dictionary', language, '@OUTPUT@', '@INPUT@'],
      install: true,
      install_dir: cldr_install_dir,
      install_tag: 'i18n',
    )
  else
    install_data(fields[1], rename: output, install_dir: cldr_install_dir, install_tag: 'i18n')
  endif
endforeach
cldr_build_dir = cldr == '' ? meson.current_build_dir() : cldr / 'locale'

catalogues += custom_target('catalogue-' + language,
  input: 'nvda.po',
  output: 'linda.mo',
  command: [msgfmt, '-o', '@OUTPUT@', '@INPUT@'],
  install: true,
  install_dir: localedir / language / 'LC_MESSAGES',
  install_tag: 'i18n',
)

#!/bin/sh
# The helper is stopped on a real removal only: an upgrade restarts it from postinstall, or through
# systemd's own helper from postremove. As postinstall, this expects nothing of the system.
#
# dpkg passes remove or upgrade, dpkg --purge purge; rpm the count of copies left, 0 on the last.
set -u

case "${1:-}" in
	remove | remove-failed | purge)
		if [ -z "${DPKG_ROOT:-}" ] && [ -d /run/systemd/system ] && command -v deb-systemd-invoke >/dev/null 2>&1; then
			deb-systemd-invoke stop linda-keyd.service >/dev/null 2>&1 || :
		fi
		;;
	0)
		if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
			systemctl --no-reload stop linda-keyd.service >/dev/null 2>&1 || :
		fi
		;;
esac

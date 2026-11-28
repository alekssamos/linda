#!/bin/sh
# What the package set up in postinstall goes with it: on a real removal the SELinux module is
# removed, as the linda-keyd packages remove theirs, and Debian's record of the unit's enablement is
# kept until a purge. On an upgrade rpm marks the helper for a restart, which systemd does at the end
# of the transaction.
#
# dpkg passes remove or upgrade, dpkg --purge purge; rpm the count of copies left, 0 on the last.
set -u

case "${1:-}" in
	0 | remove | purge)
		if command -v semodule >/dev/null 2>&1 && [ -d /sys/fs/selinux ]; then
			semodule -r linda-keyd >/dev/null 2>&1 || :
		fi
		;;
esac

if [ "${1:-}" = purge ] && command -v deb-systemd-helper >/dev/null 2>&1; then
	deb-systemd-helper purge linda-keyd.service >/dev/null 2>&1 || :
fi

case "${1:-}" in
	remove | purge)
		if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
			systemctl --system daemon-reload >/dev/null 2>&1 || :
		fi
		;;
	[1-9]*)
		if [ -x /usr/lib/systemd/systemd-update-helper ]; then
			/usr/lib/systemd/systemd-update-helper mark-restart-system-units linda-keyd.service || :
		fi
		;;
esac

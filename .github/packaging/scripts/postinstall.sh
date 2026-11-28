#!/bin/sh
# The package carries the key capture helper whole, so it sets the helper up as the separate
# linda-keyd packages do in their own maintainer scripts (packaging/deb/postinst and
# packaging/rpm/post): the helper's system user, the kernel's virtual keyboard module, the SELinux
# module that lets systemd open /dev/uinput, the polkit action reloaded now that the user it names
# exists, and the unit enabled and started.
#
# Unlike those, this script expects nothing of the system: in a container or a chroot there is no
# systemd, no sysusers, no modprobe, and none of that is an error. The files land in place either
# way, and the first boot with systemd finds them.
#
# $1 and $2 are the packagers': dpkg passes configure, abort-upgrade and the version being replaced,
# rpm the count of copies left.
set -u

if command -v systemd-sysusers >/dev/null 2>&1; then
	systemd-sysusers linda-keyd.conf || :
fi

if command -v semodule >/dev/null 2>&1 && [ -d /sys/fs/selinux ]; then
	semodule -i /usr/share/selinux/packages/linda-keyd.cil >/dev/null 2>&1 || :
fi

if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
	# polkit reads action files as the package unpacks, before the user they name exists.
	systemctl try-restart polkit.service >/dev/null 2>&1 || :
	systemctl --system daemon-reload >/dev/null 2>&1 || :
	# modules-load.d is read at boot; the unit wants /dev/uinput now.
	command -v modprobe >/dev/null 2>&1 && modprobe uinput >/dev/null 2>&1 || :
fi

if [ -x /usr/bin/deb-systemd-helper ]; then
	if deb-systemd-helper --quiet was-enabled linda-keyd.service; then
		deb-systemd-helper enable linda-keyd.service >/dev/null 2>&1 || :
	else
		deb-systemd-helper update-state linda-keyd.service >/dev/null 2>&1 || :
	fi
	if [ -z "${DPKG_ROOT:-}" ] && [ -d /run/systemd/system ] && command -v deb-systemd-invoke >/dev/null 2>&1; then
		# A first install starts it, an upgrade restarts it.
		if [ -n "${2:-}" ]; then
			deb-systemd-invoke restart linda-keyd.service >/dev/null 2>&1 || :
		else
			deb-systemd-invoke start linda-keyd.service >/dev/null 2>&1 || :
		fi
	fi
elif [ -x /usr/lib/systemd/systemd-update-helper ]; then
	# Fedora's own %systemd_post, and what presets the unit on a first install elsewhere.
	/usr/lib/systemd/systemd-update-helper install-system-units linda-keyd.service || :
elif command -v systemctl >/dev/null 2>&1; then
	systemctl --no-reload preset linda-keyd.service >/dev/null 2>&1 || :
fi

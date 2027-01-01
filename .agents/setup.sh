#!/usr/bin/env bash
# Fast, idempotent bootstrap for Linux cloud VMs without a preinstalled /nix store.
# Installs nix-bin + bubblewrap via apt when needed, sets up an unprivileged bwrap
# wrapper storing /nix under $HOME/.local/share/nix/root/nix (so the store persists
# across idle VM sleep/wake when / resets while /home persists), enables hermetic
# Nix sandboxing.
set -euo pipefail

# Ensure non-interactive bash shells (via BASH_ENV) apply ~/.bashrc exports.
touch "$HOME/.bashrc"
sed -i '/case \$- in/,/esac/d' "$HOME/.bashrc" 2>/dev/null || true

if [ ! -d /nix/var/nix ]; then
	if command -v apt-get >/dev/null 2>&1 && { [ ! -x /usr/bin/nix ] || [ ! -x /usr/bin/bwrap ]; }; then
		if [ "$(id -u)" -eq 0 ]; then
			apt_cmd=(apt-get)
		else
			apt_cmd=(sudo apt-get)
		fi
		"${apt_cmd[@]}" update -qq
		DEBIAN_FRONTEND=noninteractive "${apt_cmd[@]}" install -y --no-install-recommends bubblewrap nix-bin
	fi

	if [ -x /usr/bin/nix ] && [ -x /usr/bin/bwrap ]; then
		mkdir -p "$HOME/.local/bin" "$HOME/.config/nix" \
			"$HOME/.local/share/nix/root/nix/store" \
			"$HOME/.local/share/nix/root/nix/var/nix"

		cat >"$HOME/.local/bin/nix" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
prog="/usr/bin/$(basename "$0")"
if [ -d /nix/var/nix ]; then
	exec "$prog" "$@"
fi
store="$HOME/.local/share/nix/root/nix"
mkdir -p "$store/store" "$store/var/nix"
args=(--dev-bind /dev /dev --proc /proc --ro-bind /sys /sys --bind "$store" /nix --chdir "$PWD")
for p in /*; do
	case "$p" in
		/dev|/proc|/sys|/nix) continue ;;
	esac
	if [ -L "$p" ]; then
		args+=(--symlink "$(readlink "$p")" "$p")
	elif [ -e "$p" ]; then
		args+=(--bind "$p" "$p")
	fi
done
# Keep / read-only so unsandboxed probes cannot create /homeless-shelter,
# while bind mounts (/nix, /home, /tmp, ...) stay writable.
args+=(--remount-ro /)
exec /usr/bin/bwrap "${args[@]}" -- "$prog" "$@"
EOF
		chmod +x "$HOME/.local/bin/nix"
		for cmd in nix-build nix-shell nix-store nix-env nix-instantiate; do
			ln -sfn "$HOME/.local/bin/nix" "$HOME/.local/bin/$cmd"
		done

		cat >"$HOME/.config/nix/nix.conf" <<'EOF'
experimental-features = nix-command flakes
sandbox = true
max-jobs = 1
cores = 0
max-substitution-jobs = 16
EOF

		grep -qxF 'export PATH="$HOME/.local/bin:$PATH"' "$HOME/.bashrc" ||
			echo 'export PATH="$HOME/.local/bin:$PATH"' >>"$HOME/.bashrc"
		export PATH="$HOME/.local/bin:$PATH"
	fi
fi

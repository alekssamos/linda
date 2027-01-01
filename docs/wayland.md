# Wayland and the linda-keyd keyboard service

**If typing stops reaching applications, hold Backspace, Escape and Enter together.** The service releases all keyboards immediately. You can then type directly into applications again.

## Release the keyboard

Use the emergency chord above if you lose control of the keyboard. Linda will continue speaking. On Wayland, it will leave your keyboard alone until you ask for it back.

* On GNOME or Plasma, press Alt+F2, type `linda` and press Enter to restart an installed copy.
* From a terminal in the same Wayland session, run `linda --take-keyboard`. For a trial copy, use `nix run github:getlinda/linda -- --take-keyboard`. You can also restart Linda.
* On X11, Linda falls back to the X server. Press Linda+Shift+F12 to take the keyboard back through the service.

Keep another way to start your usual screen reader available while testing.

## What the service does

A Wayland desktop sends keystrokes to the focused application. To handle screen reader commands, Linda uses `linda-keyd`, a system service that takes keyboard input in the kernel while Linda runs in the foreground session. Linda handles its commands and passes other input to the desktop through a virtual keyboard.

Without the service, Linda can read the screen on Wayland but can't receive your commands. X11 can work without the service. When the service is running, Linda can use it on X11 too, unless you choose the X display alone under **Take keys from** in Advanced settings.

### Who can use it

The service accepts one client at a time. By default, logind and polkit allow a program belonging to the active local user to request the keyboard. Where the service provides pointer support, the same permission lets the client request pointer movement, clicks and button locks. **Other programs running as that user can also request this access.** The helper refuses clients in Flatpak and Snap sandboxes. If Linda says another program holds the keyboard and you didn't start another screen reader, investigate before typing anything private.

You can [restrict access to a group](#restrict-access-to-a-group). This limits which users are eligible. It still allows programs belonging to those users.

## Install the keyboard service

These packages contain **only the keyboard service**. Follow [the installation guide](installation.md) for the screen reader itself. Install the service with your existing screen reader running, before switching to Linda.

* **NixOS** users should [enable the flake's service module](installation.md#nixos) instead of installing a separate package.
* On other distributions, check `uname -m` and the [linda-keyd release assets](https://github.com/getlinda/linda/releases/tag/linda-keyd). The commands below are for `x86_64`.
* On `aarch64`, look for `linda-keyd_arm64.deb`, `linda-keyd.aarch64.rpm` or `linda-keyd-aarch64.pkg.tar.zst`. If the matching asset is available, substitute its name everywhere in your distribution's commands. If it is missing, [build the service from source](#build-the-service-from-source).
* For openSUSE Tumbleweed on x86-64, see the [Build Service recipes](../packaging/obs/README.md).

### Debian, Ubuntu and Linux Mint

Download the package in a terminal and install the local file. On a running system the package normally starts the service and enables it at boot.

```sh
curl -fLO https://github.com/getlinda/linda/releases/download/linda-keyd/linda-keyd_amd64.deb
sudo apt install ./linda-keyd_amd64.deb
```

### Fedora

The release RPM is unsigned. The following command disables signature checks for this installation only. Review the [release](https://github.com/getlinda/linda/releases/tag/linda-keyd) before proceeding. The RPM includes a policy module for SELinux. These commands are for a traditional Fedora installation.

```sh
sudo dnf install --no-gpgchecks https://github.com/getlinda/linda/releases/download/linda-keyd/linda-keyd.x86_64.rpm
sudo systemctl enable --now linda-keyd
```

### Arch Linux

```sh
curl -fLO https://github.com/getlinda/linda/releases/download/linda-keyd/linda-keyd-x86_64.pkg.tar.zst
sudo pacman -U ./linda-keyd-x86_64.pkg.tar.zst
sudo systemctl enable --now linda-keyd
```

### Check the service

```sh
systemctl is-active linda-keyd
```

Expect `active`. If you see `inactive` or `failed`, check `systemctl status linda-keyd`. The unit needs `/dev/uinput`. Once the service is active, [start Linda](installation.md#build-and-try-linda) and press Insert+T to hear the window title.

If Linda started before the service, it should say “Linda has the keyboard” once it connects. A normal startup may be silent about the keyboard. On some desktops Linda reminds you of the emergency chord until it has seen typing reach an application.

### Update or remove the service

**Update the helper and its service unit together.** The new helper can use an older unit for keyboard access alone. An older helper can fail to start if the new unit passes it the pointer device. To downgrade, restore the matching unit before starting the older helper.

Your distribution's updater won't track packages downloaded from the release page. When you update Linda, repeat the download and installation steps for your distribution. On Arch, restart the service with `sudo systemctl restart linda-keyd`. On NixOS, update Linda and the service together in the system configuration.

Before removing the helper, make sure you can still use your desktop. On Wayland, Linda loses keyboard commands when the service stops. Use the removal command for your package.

* Debian, Ubuntu and Linux Mint — `sudo apt remove linda-keyd`
* Fedora — `sudo dnf remove linda-keyd`
* Arch Linux — `sudo pacman -R linda-keyd`

## Build the service from source

Use this route if there is no package for your system. You need Git, Meson 1.4 or newer, Ninja, Python 3, pkg-config, a C++20 compiler, Linux input headers and the development files for D-Bus and libevdev. Look for `libdbus-1-dev` and `libevdev-dev` on Debian or Ubuntu, `dbus-devel` and `libevdev-devel` on Fedora, or `dbus` and `libevdev` on Arch.

Build just the keyboard helper with its system service files. Use `/usr` so polkit can find the action. Compile and test as yourself, then install the built files as root.

```sh
git clone https://github.com/getlinda/linda
cd linda
meson setup build-keyd --prefix=/usr -Dprogram=false -Dkeyd_only=true -Dkeyd_service=true
meson compile -C build-keyd
meson test -C build-keyd --suite engine
sudo meson install -C build-keyd --no-rebuild
```

Create the service account and load the virtual keyboard module.

```sh
sudo systemd-sysusers linda-keyd.conf
sudo modprobe uinput
```

On systems with enforcing SELinux, also install the policy module and restore the labels on the installed policy and service files.

```sh
sudo semodule -i /usr/share/selinux/packages/linda-keyd.cil
sudo restorecon -v /usr/share/polkit-1/actions/io.github.mudb0y.linda.keyd.policy /usr/lib/systemd/system/linda-keyd.service
```

Reload polkit and systemd, then enable and [check the service](#check-the-service).

```sh
sudo systemctl try-restart polkit
sudo systemctl daemon-reload
sudo systemctl enable --now linda-keyd
systemctl is-active linda-keyd
```

For later updates, run `git pull --ff-only` in the checkout and repeat the compile and test commands. Make sure another screen reader is available before stopping the old helper with `sudo systemctl stop linda-keyd`. Repeat the install command to replace both the binary and the service unit. Run `sudo systemctl daemon-reload`, then `sudo systemctl start linda-keyd` and [check the service](#check-the-service).

## Restrict access to a group

On NixOS, define the group and set the service's `allowedGroup` option. Add `"linda"` to the relevant users' `extraGroups` before rebuilding.

```nix
users.groups.linda = { };
services.linda-keyd.allowedGroup = "linda";
```

Elsewhere, first create a group and add the intended users. Save this rule as `/etc/polkit-1/rules.d/50-linda-keyd.rules`, replacing `linda` with your group name. The rule denies access to non-members. The active-session checks still apply to members.

```js
polkit.addRule(function(action, subject) {
  if (action.id == "io.github.mudb0y.linda.keyd.capture" && !subject.isInGroup("linda")) {
    return polkit.Result.NO;
  }
});
```

## Desktop testing and known limitations

The following results come mainly from NixOS virtual machines. A user also reported success with GNOME on Arch Linux. The rig tests Chromium and Electron browse-mode shortcuts under headless Mutter and sway. Results can differ on a full desktop.

### Across desktops

* The tests covered starting Linda, using Insert and Caps Lock as modifiers, typing echo and Polish AltGr characters. They also checked that the keyboard was released when Linda froze, that restarting the service restored access and that the emergency chord worked. In the freeze tests, typing reached applications again after about three seconds.
* When you switch the keyboard layout, Linda says its name. It says nothing on GNOME and Plasma, which show the layout themselves.
* Mouse tracking, the mouse wheel commands, moving between the mouse and the navigator object, Screen Curtain and Visual Highlight are unavailable on Wayland. **Your screen remains visible even if you previously enabled Screen Curtain.**
* You can click or lock the left and right buttons at the current pointer position when `linda-keyd` grants pointer support. A separate virtual pointer handles these requests. A keyboard-only client keeps its usual keyboard device. The service needs systemd 253 or newer to supply the second device descriptor with `OpenFile=`. With an older service or without that descriptor, Linda announces “Not available in this Wayland session” and keyboard handling continues.
* Linda announces a click when the helper confirms that it sent both the press and release. A refused move cancels queued clicks. Changing sessions releases held buttons. Linda cannot track the physical pointer or detect a left-handed mouse configuration on Wayland.
* The service leaves devices that combine a keyboard and a pointing device alone. Linda reports this and their keys go directly to applications.
* If Orca is running too, you may hear speech twice and lose access to Orca's Insert commands.
* We have limited information about COSMIC, Hyprland, river, labwc and Steam's gamescope session. On an unrecognised desktop Linda uses the system keyboard layout, which may differ from the one configured in the desktop.

### GNOME

GNOME 51 testing covered switching layouts, Firefox navigation, Remote Access, Linda's menu and settings, the clipboard, Alt+Tab, the run dialog, administrator and keyring prompts, the lock screen and switching to a text console and back. GNOME 49 and 50 had narrower keyboard and console tests using GTK's Wayland input method.

* A Linda dialog behind another window can take a second or two to receive focus. You may briefly hear a suggestion to use Alt+Tab.
* A letter typed immediately after Alt+Tab can reach the wrong place or trigger browse navigation on the page you just left.
* On GNOME 49 and 50, with Polish and US English input sources and US English selected, Linda may misidentify right Alt and miss typing echo for AltGr combinations.
* The number of stars spoken for a password can be inaccurate. Only GNOME 51's lock screen was tested.

### KDE Plasma

Plasma 6.8 testing covered Firefox navigation, Linda's dialogs, the clipboard, Alt+Tab, KRunner, the lock screen and parts of the administrator prompt. Plasma 6.5, 6.6 and 6.8 tests covered switching layouts with Meta+Alt+K and switching to a console and back.

* The administrator prompt's message and authentication failure notice aren't read.
* On Plasma 6.5 and 6.6, KRunner can lose letters typed while it first opens after sign-in. Those versions' lock screens are untested.

### sway

sway 1.12 testing included layout switching, Linda's dialogs and the clipboard.

* After returning from a text console, the first key can go towards restoring focus. Keys typed during the first second can be lost.
* Keyboard lock lights can go out when the service takes over. Linda may misreport Num Lock, and pressing Caps Lock can turn Num Lock off.
* Linda doesn't see options such as `xkb_options` set in sway's configuration. Lockers including swaylock are untested.

### niri

Linda follows the keyboard layout niri says is in use, however you switch it. This was tested with niri 26.04 on Arch Linux.

* niri doesn't let a new window take the keyboard from a full screen window. Linda asks niri for it for its own dialogs and menu. Other programs' windows, password prompts among them, can still open without it. Press Alt+Tab to reach them.
* niri doesn't start a program that shows administrator password prompts. Start one from its configuration, such as MATE's or KDE's polkit agent.

## Test your session

Run `linda --session-report` or `nix run github:getlinda/linda -- --session-report`. Check the session kind, the detected desktop and whether Linda found the service socket.

Start Linda. Try Linda+T for the title, a short phrase in a text field, Linda+N for the menu and H for the next heading in Firefox. If you test the emergency chord, read [how to regain access](#release-the-keyboard) first.

[Report your results](../CONTRIBUTING.md#report-a-problem) with the desktop version, the session report, what you tried and what you heard. Review any logs for private data before sharing them.

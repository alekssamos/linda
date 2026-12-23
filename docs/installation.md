# Install Linda on Linux

This guide installs the screen reader through Nix. You can use Nix alongside your distribution's package manager. If you already have Nix with flakes enabled, go to [build and try Linda](#build-and-try-linda). On NixOS, see [the NixOS instructions](#nixos).

Keep your current screen reader available while you set up Linda. Make sure you know how to start it again before you switch.

## Check your session

Run these commands from a terminal on the desktop you want Linda to read.

```sh
uname -m
echo "$XDG_SESSION_TYPE"
systemctl --user is-active pipewire
```

* **Architecture.** Linda runs on `x86_64` (64-bit Intel or AMD) and `aarch64` (64-bit ARM).
* **Session.** With `x11` Linda can take commands directly from the X server. With `wayland` you also need [the linda-keyd keyboard service](wayland.md#install-the-keyboard-service). Linda can speak without it on Wayland, but you won't be able to give Linda keyboard commands.
* **Audio.** On a systemd desktop, look for `active`. If PipeWire starts on demand, try playing audio first. Resolve any sound issues before stopping your current screen reader.
* **Accessibility.** Linda needs the AT-SPI accessibility bus. Most desktop installations include it as `at-spi2-core`.

If you prefer X11 and your distribution provides it, choose an X11 or Xorg session at the login screen. Check the session type again after signing in.

## Get Nix

Run `nix --version`. If it prints a version, skip to [enable flakes](#enable-flakes). Otherwise follow the directions for your distribution.

### Debian, Ubuntu and Linux Mint

Install the accessibility bus and the tools used by the Nix installer.

```sh
sudo apt install at-spi2-core curl xz-utils
```

On Debian 13 you can use [Debian's Nix package](https://packages.debian.org/en/stable/devel/nix-setup-systemd). Sign out and back in after joining the group.

```sh
sudo apt install nix-setup-systemd
sudo adduser "$USER" nix-users
```

On Ubuntu, Linux Mint or Debian with an older Nix, follow [the Nix installer instructions](#other-distributions) below.

If your system uses PulseAudio and you decide to move to PipeWire, `sudo apt install pipewire-audio` can replace your sound server. Check the proposed package changes before accepting. Sign out and back in, then verify audio with your existing screen reader.

### Fedora

On a system that offers [Fedora's Nix daemon package](https://packages.fedoraproject.org/pkgs/nix/nix-daemon/), install it with the client and start the service.

```sh
sudo dnf install nix nix-daemon at-spi2-core
sudo systemctl enable --now nix-daemon
```

These commands assume a traditional DNF installation. For image-based systems such as Bazzite, see the [Fedora packaging discussion](https://github.com/getlinda/linda/issues/212).

### Arch Linux and derivatives

```sh
sudo pacman -S --needed nix at-spi2-core
sudo systemctl enable --now nix-daemon
```

If Nix reports that it can't access the daemon socket, check whether you need to join `nix-users`. Run `sudo gpasswd -a "$USER" nix-users` and sign in again if required.

For a new audio setup, the usual packages are `pipewire`, `pipewire-pulse` and `wireplumber`. Changing audio servers can interrupt speech.

### openSUSE Tumbleweed

```sh
sudo zypper install nix at-spi2-core
sudo systemctl enable --now nix-daemon
```

If you want to build RPMs, see the [openSUSE Build Service guide](../packaging/obs/README.md).

### Other distributions

Follow the [official Nix installation instructions for Linux](https://nixos.org/download/). Choose the installation method that fits your system. The recommended multi-user installer assumes systemd, sudo access and SELinux disabled. On a system with SELinux enabled, check for a distribution package first. Open a new terminal after installation.

### Enable flakes

If you haven't enabled flakes yet, create `~/.config/nix` with `mkdir -p ~/.config/nix`. Add the following line once to `~/.config/nix/nix.conf`. If you already set `extra-experimental-features`, add the two names to that setting.

```ini
extra-experimental-features = nix-command flakes
```

On NixOS you can set `nix.settings.experimental-features = [ "nix-command" "flakes" ];` in your system configuration instead.

## Build and try Linda

1. On Wayland, [install and check linda-keyd](wayland.md#install-the-keyboard-service) before switching readers. Read [how to release the keyboard](wayland.md#release-the-keyboard) first.
2. Keep your current reader running. This [build command](https://nix.dev/manual/nix/stable/command-ref/new-cli/nix3-build.html) downloads dependencies and compiles Linda without starting it. Allow several gigabytes and some time for the first build.

   ```sh
   nix build --no-link github:getlinda/linda
   ```

3. Once the build succeeds, stop your other screen reader to avoid overlapping speech. Run Linda as your regular user.

   ```sh
   nix run github:getlinda/linda
   ```

4. Listen for the welcome dialog on first run. Insert is the default Linda key. Press Insert+T to hear the window title, Insert+N for the menu or Insert+Q to quit. If you hear nothing, restart your usual reader and check [troubleshooting](../readme.md#when-something-goes-wrong).

To pass options through `nix run`, put them after `--`. For example, `nix run github:getlinda/linda -- --session-report` describes the session and exits.

## Install, update or remove Linda

For a lasting `linda` command, [install Linda in your Nix profile](https://nix.dev/manual/nix/stable/command-ref/new-cli/nix3-profile-add.html) as your regular user. On NixOS you can instead add it to your system configuration [below](#nixos).

```sh
nix profile install github:getlinda/linda
command -v linda
```

Start it with `linda`. Running the command again replaces the existing copy on that display.

To [upgrade just Linda](https://nix.dev/manual/nix/stable/command-ref/new-cli/nix3-profile-upgrade.html), check its name with `nix profile list`. If it is listed as `linda`, run the following command and then restart Linda.

```sh
nix profile upgrade linda
```

If you installed the keyboard service separately, [update the service too](wayland.md#update-or-remove-the-service).

To remove the profile installation, first disable [automatic startup](#start-linda-when-you-sign-in) if you enabled it. Quit Linda and run `nix profile remove linda`, substituting the name from `nix profile list` if it differs. Your settings remain in `~/.config/linda`.

## Start Linda when you sign in

For speech before entering your password with LightDM GTK Greeter or Slick Greeter, see [LightDM login screen speech](lightdm.md).

Once the installed `linda` command works, open Linda+N, Preferences, Settings, General. Select **Start Linda after I sign in** and save the change. Clear the same checkbox to turn it off. A trial copy started with `nix run` may have no lasting launcher to use after an update.

* **MATE** also lets you register Linda as the desktop's preferred screen reader. Run `linda --register-desktop` to select it and enable startup. Run `linda --unregister-desktop` to restore MATE's defaults and turn Linda's startup off.
* **GNOME** starts Orca from its own screen reader shortcut. Use Linda's startup setting and check that the desktop isn't starting both readers.
* **sway** uses its own configuration. Add `exec linda` there if `linda` is on sway's PATH. Remove that line to undo the change.

If you manage desktop entries yourself, use `~/.config/autostart/linda.desktop`. Set `Exec` to the full path printed by `command -v linda`. Avoid a versioned `/nix/store` path that may disappear after an update.

## Speak the Plasma Login Manager screen

Plasma Login Manager can start Linda on its Wayland sign-in screen **before** anyone signs in. This is a separate, system-wide choice. It applies to distribution installations under `/usr` with the Plasma Login Manager integration. SDDM, the Plasma lock screen and personal Nix profiles use different startup paths.

Linda runs as the `plasmalogin` account with eSpeak NG and a fresh, private configuration. It reads focus changes through AT-SPI. The greeter keeps the keyboard. Linda does not load personal settings or add-ons. Install Orca and make sure you can reach an administrator console before enabling this option. Test on a spare login session or in a VM first.

Check the installation and enable speech for the next sign-in screen.

```sh
test -x /usr/bin/orca && /usr/bin/python3 -ISB /usr/lib/linda-gdm/launch.py --verify && sudo touch /etc/linda-plasma-enabled
```

Save your work and sign out. Avoid restarting the display manager from your desktop, which can close the session without saving.

If Linda fails to start, systemd tries Orca. A running reader can also fall silent. From a separate administrator console or SSH session, check that Orca is installed and switch the **current** sign-in screen to it.

```sh
test -x /usr/bin/orca && sudo systemctl --user --machine=plasmalogin@.host start linda-plasma-orca.service
```

This stops Linda before starting Orca in the greeter session. Plasma Login Manager 6.8.3 has no built-in shortcut for this switch. Returning to the next sign-in screen starts Linda again.

To disable speech through Linda or before removing the package, run `sudo rm -f /etc/linda-plasma-enabled`. This leaves the current sign-in screen alone. The next one uses its previous setup. No display manager configuration or keyboard helper changes are needed.

## Braille

Start BRLTTY and check that it drives your display. Linda's **Automatic** braille display setting can then find it through BrlAPI. If your distribution grants access through the `brlapi` group, add your account and sign out and back in. The deb and rpm packages that the workflow in this repository builds carry BrlAPI's client library and its Python binding themselves, so there only BRLTTY, its display drivers and the group are the system's.

```sh
sudo usermod -aG brlapi "$USER"
```

On NixOS, enable `services.brltty.enable = true;` and add `"brlapi"` to your user's `extraGroups`.

## NixOS

Enable AT-SPI and PipeWire in your configuration. Keep the AT-SPI setting on Plasma even if you have disabled Orca.

```nix
services.gnome.at-spi2-core.enable = true;
services.pipewire.enable = true;
services.pipewire.pulse.enable = true;
```

With [flakes enabled](#enable-flakes), X11 users can [try Linda](#build-and-try-linda) immediately. On Wayland, enable the keyboard service as shown below. On X11 the service is optional. If you leave it out, omit both the module import and `services.linda-keyd.enable`.

### Systems configured with a flake

Merge the Linda input, module and package into your existing `/etc/nixos/flake.nix`. Keep your own host name and nixpkgs input. This example calls the host `myhost`.

```nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    linda.url = "github:getlinda/linda";
  };

  outputs = { nixpkgs, linda, ... }: {
    nixosConfigurations.myhost = nixpkgs.lib.nixosSystem {
      modules = [
        ./configuration.nix
        linda.nixosModules.linda-keyd
        ({ pkgs, ... }: {
          environment.systemPackages = [ linda.packages.${pkgs.stdenv.hostPlatform.system}.default ];
          services.linda-keyd.enable = true;
        })
      ];
    };
  };
}
```

Apply the change with `sudo nixos-rebuild switch`. To update the Linda input later, run `nix flake update linda` in the directory containing the system flake, then rebuild.

### Systems configured with configuration.nix

Save this module as `/etc/nixos/linda.nix`.

```nix
{ pkgs, ... }:
let
  linda = builtins.getFlake "github:getlinda/linda";
in
{
  imports = [ linda.nixosModules.linda-keyd ];
  environment.systemPackages = [ linda.packages.${pkgs.stdenv.hostPlatform.system}.default ];
  services.linda-keyd.enable = true;
}
```

Add `./linda.nix` to the existing `imports` list in `/etc/nixos/configuration.nix`. Apply the change with `sudo nixos-rebuild switch`. Use `sudo nixos-rebuild switch --refresh` to pick up a newer revision.

### Check the NixOS service

If you enabled the service, `systemctl is-active linda-keyd` should print `active`. Start `linda` as your regular user. See [keyboard access and recovery](wayland.md) for what to expect and how to restrict access.

To remove a system installation, undo the Linda package and module changes in your configuration and rebuild. Keep your other system packages and services in place.

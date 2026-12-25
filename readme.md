# Linda

Linda Is Non-visual Desktop Access, a screen reader for Linux based on NVDA. If you use NVDA on Windows, you already know Linda's keyboard commands, settings and browse mode. Linda reads applications through AT-SPI, speaks through PipeWire and supports braille displays through BRLTTY.

* [Try Linda](#try-it) or [set it up on your distribution](docs/installation.md).
* [Learn the first few commands](#using-it) or [start Linda when you sign in](docs/installation.md#start-linda-when-you-sign-in).
* [Set up keyboard access on Wayland](docs/wayland.md) or [get typing back if it stops](#the-emergency-chord).
* [Troubleshoot a problem](#when-something-goes-wrong) or [report it to Linda](https://github.com/getlinda/linda/issues/new).
* [Before contributing](#before-contributing), check [the ongoing packaging work](https://github.com/getlinda/linda/issues/232).

Linda is based on NVDA 2026.3.1 by NV Access and the NVDA contributors. This is an independent project. Please send Linux port questions and reports to the Linda maintainers. NV Access does not maintain or endorse Linda.

## Try it

You need 64-bit Linux on Intel, AMD or ARM, a graphical session, PipeWire, AT-SPI and Nix with flakes enabled. If you're new to Nix, follow the [installation guide for your distribution](docs/installation.md#get-nix).

Check your session in a terminal.

```sh
echo "$XDG_SESSION_TYPE"
```

* **X11** (`x11`) lets Linda handle commands directly. You can try it without installing a keyboard service.
* **Wayland** (`wayland`) requires [linda-keyd](docs/wayland.md#install-the-keyboard-service) for keyboard commands. Set it up while you still have your usual screen reader. Without the service Linda can speak but won't respond to shortcuts.

The first build can take twenty minutes or more and several gigabytes of disk space. Keep your current screen reader running while Nix builds Linda.

```sh
nix build --no-link github:getlinda/linda
```

Once the build succeeds, make sure you can restart your usual reader, then stop it to avoid overlapping speech. Run this command as your regular user to start Linda.

```sh
nix run github:getlinda/linda
```

On first launch, listen for the welcome dialog. Press **Insert+T** to hear the window title, **Insert+N** to open the menu or **Insert+Q** to quit. Starting Linda again replaces the existing copy on that display.

### The emergency chord

**If typing stops reaching applications, hold Backspace, Escape and Enter together.** The keyboard service releases the keyboards. On Wayland, run `linda --take-keyboard` in the same session or restart Linda when you're ready. See [keyboard recovery](docs/wayland.md#release-the-keyboard) for trial copies and X11.

## Installing it for good

To keep the `linda` command in your Nix profile, run `nix profile install github:getlinda/linda`. You can then start the reader with `linda`. For automatic startup, select **Start Linda after I sign in** in General settings.

* [NixOS configuration](docs/installation.md#nixos)
* [Setup for Debian, Ubuntu and Mint](docs/installation.md#debian-ubuntu-and-linux-mint), [Fedora](docs/installation.md#fedora), [Arch](docs/installation.md#arch-linux-and-derivatives) and [openSUSE Tumbleweed](docs/installation.md#opensuse-tumbleweed)
* [Install, update or remove Linda](docs/installation.md#install-update-or-remove-linda)
* [Start at sign-in, including MATE and sway](docs/installation.md#start-linda-when-you-sign-in)
* [Connect a braille display](docs/installation.md#braille)

### Starting Linda at the GNOME login screen

Install Linda with Meson using `--prefix=/usr`, the standard `/usr/share` data directory, and a
system-wide Python 3.13 or newer environment. Polkit only reads the system action directory, so an install
under `/usr/local` does not provide greeter integration. Linda checks the installed code, interpreter,
dependencies and their paths for root ownership and group/world write permissions before enabling
the feature and before starting it in GDM.

In GNOME's desktop session, select **Start Linda at the GNOME login screen** in Linda's General
settings and authenticate as an administrator. The preference is off by default and applies to
the entire machine. The greeter uses eSpeak NG and a temporary configuration. The reader runs
while the greeter has the seat and resumes when you return to it with **Switch User**. The personal
autostart setting still controls Linda after sign-in.

The greeter masks all editable text, including the username in **Not listed?**. GNOME can expose a
revealed password as an ordinary editable field. The same mask covers that case without relying on
the field's name, language or prior focus. GNOME handles keyboard navigation directly. If the reader
crashes, Linda tries again after two seconds. Repeated startup failures increase the delay to at most
30 seconds. Returning to the login screen with **Switch User** clears the delay.

### linda-keyd on other distributions

The [linda-keyd release](https://github.com/getlinda/linda/releases/tag/linda-keyd) contains the keyboard service only. Follow the [service installation instructions](docs/wayland.md#install-the-keyboard-service) for your package manager and processor. [Update the service](docs/wayland.md#update-or-remove-the-service) when you update Linda.

## Using it

The **Linda key** is Insert by default. You can also use Caps Lock by selecting it in the welcome dialog or Keyboard settings. Where NVDA's documentation says “NVDA key”, use your Linda key.

* **Control** stops speech. **Linda+1** turns input help on or off. With help on, press a key to hear what it does.
* **Linda+N** opens the menu. Choose Preferences, then Settings. **Linda+Q** opens the exit dialog.
* **Linda+T** reads the window title. To read continuously from the current position, press **Linda+Down Arrow** in the desktop layout or **Linda+A** in the laptop layout.
* In browse mode, **H** moves to the next heading, **K** to a link, **F** to a form field and **T** to a table. **Linda+F7** opens the elements list. **Linda+Space** switches between browse and focus modes.
* **Linda+F2** passes the next key to the application.
* **Linda+Ctrl+W** opens Virtual Review, a read-only copy of the focused window's accessible text. Read with the arrow keys, select with Shift and the navigation keys, and copy with Ctrl+C. Escape closes it.

The Help menu opens the [NVDA user guide](https://download.nvaccess.org/documentation/userGuide.html). In a dialog, F1 opens help for the current control. Windows setup instructions don't apply to Linda.

## Where it stands

The maintainer uses Linda daily on MATE with X11. Linda changes frequently. If you depend on speech or braille, keep a way to start another reader while you try a new setup.

* **Desktop and web.** Linda reads GTK and Qt applications, terminals, Firefox, Chromium and Electron applications. Browse mode supports forms, tables, live regions and quick navigation. Chromium can switch speech languages within a paragraph. Firefox switches between marked paragraphs but can miss changes within one.
* **Chat.** While Konversation is in front, Linda announces new messages in the visible conversation. In a read-only Qt transcript, use the arrow keys to read, Ctrl+Left or Ctrl+Right to move by word, and Ctrl+Home or Ctrl+End to reach the first or last line. While Pidgin is in front, Linda speaks new messages and typing notices from all its conversations, including background tabs and chat room join and leave lines. **Linda+5** toggles these announcements along with other dynamic content, such as terminal output.
* **OCR on X11 and Wayland.** To read text in an image, move the navigator object to it and press **Linda+R**. Use the arrow keys to read the result and Escape to close it. Install Tesseract and the language data you need, or use the Nix package `github:getlinda/linda#linda-tesseract`. On KDE Plasma Wayland, Linda+R recognizes the navigator object and Linda+Shift+R recognizes the foreground window. Linda+Control+Shift+R uses the desktop ScreenCast portal on compatible Wayland sessions, with optional GStreamer and PipeWire dependencies. Wayland recognition is currently read-only and does not support refreshing results or activating recognized text. See the user guide for requirements and authorization instructions.
* **Speech and braille.** The Nix build includes eSpeak NG and [openevv](https://github.com/Mudb0y/openevv). Linda supports BRLTTY, object navigation, the review cursor and Remote Access, including connections to NVDA on Windows.
* **Add-ons.** Some Windows NVDA add-ons work with Linda if they use only NVDA's own interfaces. Linda will never officially support Windows add-ons, third-party synthesizer add-ons or third-party voice packages. Their developers are responsible for Linux compatibility. [Where to report a problem](CONTRIBUTING.md#report-a-problem).
* **Scripts.** Linda responds to `PresentMessage` on `org.gnome.Orca.Service` while running. The standalone `linda say "Hello"` command speaks once and exits.
* **Windows applications.** See [Wine, Steam Proton and Bottles](docs/wine.md) for automatic discovery, prefix setup and troubleshooting. The Wine bridge is available on 64-bit Intel and AMD systems.
* **Login and lock screens.** Linda can [read the GNOME login screen](#starting-linda-at-the-gnome-login-screen) and start after sign-in. MATE's locker works on X11. Xfce and Cinnamon lockers remain untested. Windows-only features such as sound split and audio ducking are unavailable.

### Wayland sessions

The [Wayland guide](docs/wayland.md#desktop-testing-and-known-limitations) covers GNOME, Plasma and sway, including tested versions, lock screens, layouts and known focus issues. On Wayland, an updated `linda-keyd` and its systemd unit can provide left and right clicks and button locks at the current pointer position. This requires systemd 253 or newer. Mouse tracking, scrolling with mouse commands, routing between the pointer and navigator object, Screen Curtain and Visual Highlight remain unavailable. **The screen remains visible even if you previously enabled Screen Curtain.**

### If an application is silent

Start Linda before Chromium, Electron and Qt applications. If an application is already open and silent, restart it. For applications that check accessibility only at startup, you can also set these variables in your desktop session environment and sign in again.

```sh
export ACCESSIBILITY_ENABLED=1
export QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1
```

## When something goes wrong

The commands below assume you installed `linda`. With `nix run`, pass arguments after `--`. For example, `nix run github:getlinda/linda -- --session-report` prints session details without starting Linda.

* **No speech.** Check `systemctl --user is-active pipewire`. Run `linda say "Hello"` to test speech separately and read the diagnostic it prints.
* **Linda stopped responding.** Start it again. If typing is blocked, use [the emergency chord](#the-emergency-chord) first.
* **Linda speaks but ignores commands.** Run `linda --session-report`. On Wayland, check `systemctl is-active linda-keyd` and follow the [service checks](docs/wayland.md#check-the-service).
* **Trouble after changing settings or adding an add-on.** Try `linda --disable-addons` or use a new settings directory with `linda -c ~/linda-fresh-settings`. Your usual settings are in `~/.config/linda`.
* **One application is silent.** Check [application startup and accessibility settings](#if-an-application-is-silent).

[Report a problem](CONTRIBUTING.md#report-a-problem) with what you did, what you heard and what you expected. **Read logs before sharing them.** The current log is normally `~/.local/state/linda/nvda.log`. Debug and input/output logging can include anything spoken, including private text and typing echo.

## Before contributing

Small fixes and reports from real machines are welcome. Check the [contribution guide](CONTRIBUTING.md) for how to find work in progress, test a change and share logs safely.

**Please agree on the scope with a maintainer before starting a large change.** This includes packaging, installers, updates, build and release workflows, architecture and substantial changes to shared NVDA code.

We are already working on native packages. [Join the packaging discussion in #232](https://github.com/getlinda/linda/issues/232) to coordinate work or volunteer to test on your distribution.

## Building and working on it

See the [build and test guide](docs/building.md) for development shells, Meson, the sandboxed test rig and staged installations. The [openSUSE Build Service guide](packaging/obs/README.md) covers native Tumbleweed RPMs.

## Licence and credit

Linda is free software under the GNU General Public License, version 2 or later, as NVDA is. [copying.txt](./copying.txt) has the full terms, including NVDA's own exceptions.

Nearly all of Linda is NVDA. The credit for it belongs to NV Access and to the hundreds of people in [contributors.txt](./contributors.txt).
NVDA is a registered trademark of NV Access Limited.

Linda's Resource Monitor commands (`Linda+Shift+E`) follow the design of the [Resource Monitor add-on for NVDA](https://github.com/kefaslungu/resourceMonitor) by Alex Hall, Joseph Lee, Kefas Lungu, Beqa Gozalishvili, Tuukka Ojala, Ethin Probst, Kevin Derome, Wencong, Jonathan Rodriguez and other NVDA contributors, which is also under the GPL.

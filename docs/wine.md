# Windows applications under Wine and Proton

Start Linda and open your Windows application as usual. Move between controls with **Tab** and listen for their names. Linda also looks for applications that were already running when you started it. A game that uses the NVDA Controller Client can send speech and braille directly to Linda.

You need a build of Linda that includes the Wine bridge. The [Nix package](installation.md) includes it on 64-bit Intel and AMD systems. Use a 64-bit Wine prefix with WoW64 (Wine 11.0 or later) for both 32-bit and 64-bit applications. On Wayland, set up [keyboard access](wayland.md) for Linda commands.

If you hear nothing, check which launcher you use.

* [Steam and Proton](#steam-and-proton) can run games in a container. Try a Steam launch option first.
* [Bottles installed through Flatpak](#bottles-installed-through-flatpak) can use its own Wine installation.
* For [Wine, Lutris, Heroic or another runner](#set-up-a-wine-prefix), check that Linda has the correct prefix and Wine executable.

## Set up a prefix from the Tools menu

1. Close the Windows applications in the prefix. Open Linda's menu with **Linda+N** and choose **Tools → Wine prefix setup**. This command appears when your build includes the Wine bridge.
2. Use the arrow keys to select a prefix. Linda reads its name, launcher, architecture and setup status. Choose **Browse** if it's missing. Select the folder containing `system.reg` and `drive_c`.
3. Tab to **Details** to review the paths. Use **Choose loader** if the Wine executable is missing or belongs to a different runner. For a Flatpak bottle, choose the executable under the bottle's `runners` directory.
4. If the application provides its own Controller Client, you can uncheck **Install missing NVDA Controller Client DLLs** for that prefix. This leaves existing libraries in place.
5. Choose **Set up selected** and check the paths before confirming. **Set up all** lists every detected prefix and skips ones without a loader. Wait for the completion message, then start the application from its usual launcher.

Use **Refresh** to scan again. To undo a setup, select the prefix and choose **Remove setup**. This removes Linda's services and files and keeps the prefix and its applications.

## Steam and Proton

Wait for the game itself to start. Linda ignores Steam launchers waiting for a game to exit and Wine services left running after it closes.

If Linda cannot reach the game inside Steam's container, open the game's Properties in Steam. Save any existing launch options so you can restore them. If the field is empty, put this line in **Launch Options** exactly as shown, including `%command%`.

```text
linda --wine-exec %command%
```

Steam must be able to find the `linda` command. Start Linda, then launch the game again. To undo the change, restore the previous launch options.

### Configure one game permanently

An alternative is to set up the game's prefix, the directory where Wine keeps that game's Windows files and settings. Launch the game once to create the prefix, then close it. Check the game's numeric Steam app ID, the library location and the Proton version selected for the game.

This example uses app ID `123456` and Proton Experimental in the default Steam library. Replace them with your own values. Check that the prefix already exists, since setup can create a new one if you get the path wrong.

```sh
appid=123456
steamapps="$HOME/.local/share/Steam/steamapps"
prefix="$steamapps/compatdata/$appid/pfx"
loader="$steamapps/common/Proton - Experimental/files/bin/wine"
if [ -f "$prefix/system.reg" ] && [ -x "$loader" ]; then
  linda --setup-wine --wine-prefix "$prefix" --wine-loader "$loader"
else
  echo "Check the game ID, library path and Proton version."
fi
```

Start the game again from Steam. To remove the setup, use the same paths with `--unsetup-wine` in place of `--setup-wine`.

## Bottles installed through Flatpak

Close the Windows applications in the bottle before setup. Replace `My Bottle` with your bottle's folder name. Linda looks up the runner in `bottle.yml`.

```sh
data="$HOME/.var/app/com.usebottles.bottles/data/bottles"
linda --setup-wine --wine-prefix "$data/bottles/My Bottle"
```

If the runner isn't detected, add `--wine-loader "$data/runners/soda-11.0-10/bin/wine"`, replacing `soda-11.0-10` with your runner's name. With both paths in these directories, Linda runs the selected Wine loader and its matching wineserver inside the Bottles Flatpak. You do not need a separate system Wine installation. Linda mirrors its bridge information into the bottle's `C:\ProgramData\Linda` directory without changing Flatpak permissions.

Start the application again from Bottles. To remove the setup, use the same paths with `--unsetup-wine`.

## Set up a Wine prefix

Linda usually finds Wine, Lutris, Heroic and custom runners automatically. A Wine prefix contains the Windows files and settings for one or more applications. If automatic discovery fails, close applications using that prefix and run setup as the user who runs Wine.

For the default `~/.wine` prefix, run this command.

```sh
linda --setup-wine "$HOME/.wine"
```

To remove Linda's services, helper files and Controller Client DLLs from that prefix, run this command.

```sh
linda --unsetup-wine "$HOME/.wine"
```

For other prefixes, use `--wine-prefix` and pass the matching runner's Wine executable with `--wine-loader`, as in the [Bottles example](#bottles-installed-through-flatpak). Use the same paths for removal. Without an explicit prefix, Linda checks `$STEAM_COMPAT_DATA_PATH/pfx`, then `$WINEPREFIX` and finally `~/.wine`.

Setup runs without a display and leaves a running Linda instance alone. It initializes a new prefix with `wineboot --init` if needed. You can repeat setup to refresh the files. Use `--no-services` to skip registering Windows services or `--json` to print machine-readable results.

If a game ships its own Controller Client, add `--no-shims` to `--setup-wine` to skip installing Linda's Controller Client DLLs. Automatic discovery and `--wine-exec` respect that choice for this prefix. Existing files stay in place. To enable installation again, repeat setup without `--no-shims`.

## Wine Mono and Gecko on first launch

Wine can wait for your answer before it starts Linda's bridge. On X11, Linda announces the prompt and explains the initial choices. Install is the default button. Press Escape to cancel. During this step Linda cannot track the individual buttons or download progress. Use **Linda+R** to read the window with Tesseract OCR if available.

If you cancel, let Wine finish setting up the prefix. You can reopen the installer with Linda running to hear the full explanation and move between the buttons with **Tab**. For standard Wine, run the command for the component you need from the same environment, with the same `WINEPREFIX` as before.

* For Mono, run `wine control appwiz.cpl,,install_mono`.
* For Gecko, run `wine control appwiz.cpl,,install_gecko`.

## Troubleshooting

* **Wine prefix setup is missing from Tools.** This command needs a build with the Wine bridge and a session that can save settings. Check that you're running your usual copy of Linda outside secure mode.
* **A game keeps talking after you tell it to stop.** If you previously set up the prefix, close its applications and [repeat setup](#set-up-a-prefix-from-the-tools-menu) after updating Linda. This refreshes the bridge files inside the prefix. Linda handles stop requests from a foreground game's UI Automation notifications, including those sent by Prism.
* **A Wine setup window opens without a focused button.** Once the bridge connects, Linda reads the active dialog and you can use object navigation to review its text, progress bar and buttons.
* **The game speaks but Linda can't read its controls.** A game can send messages to Linda without exposing controls to accessibility tools. A pure `win32` prefix supports the 32-bit Controller Client only. The full accessibility bridge needs a 64-bit prefix with WoW64.
* **Linda cannot find the Wine binaries.** Check that your package includes the Wine bridge. For a build from source, see the [developer reference](#developer-reference).
* **The log mentions an isolated mount namespace.** Use the [Steam launch option](#steam-and-proton) or [set up the prefix](#set-up-a-wine-prefix) to let the application connect from inside its container.
* **A previously configured prefix stopped working.** Check the runner path, then repeat setup. If that fails, remove the setup and add it again using the same prefix and runner.
* **You need more detail.** Start Linda with `--debug-logging` and look in `~/.local/state/linda/nvda.log` for `Wine discovery:` or `Wine bridge`. **Debug logs can include private text, including typing echo.** [Review and redact logs](../CONTRIBUTING.md#report-a-problem) before sharing excerpts. Keep `wine-bridge.json` private. It contains connection credentials.

## How the bridge works

Linda uses Windows helper programs without patching Wine. They connect to Linda over authenticated loopback TCP (`127.0.0.1`) using `$XDG_RUNTIME_DIR/linda/wine-bridge.json`.

### Accessibility and Controller Client support

* **MSAA, IAccessible2 and UI Automation.** Linda tracks focus, menus, alerts, live regions, carets and selections. It supports character, word, line and paragraph navigation through `TextInfo` and identifies each executable's architecture and `AppModule`.
* **Browse mode.** `WineBuffer` supports UIA `Document` and `TextPattern`, MSHTML and IAccessible2 documents. Features include quick navigation, the elements list, focus mode and table navigation.
* **NVDA Controller Client v1 to v3.** Linda supports `nvdaController_testIfRunning`, `speakText`, `cancelSpeech`, `brailleMessage`, `speakSsml`, `setOnSsmlMarkReachedCallback`, `isSpeaking` and `getProcessId`. Applications can load their own 32-bit or 64-bit client DLLs through the `NvdaCtlr.<session>.<desktop>` RPC endpoint or use the copies Linda installs.
* **Screen reader detection.** While Linda runs, `linda_ncalrpc_host{64,32}.exe` exposes NVDA's hidden `wxWindowClassNR` / `"NVDA"` window and sets `SPI_SETSCREENREADER` on the interactive desktop for libraries such as Tolk.

### Automatic discovery

1. Linda looks for Wine processes owned by the current user in `/proc` and checks for live `/tmp/.wine-<uid>/server-*` sockets. It prioritizes the focused window.
2. It identifies the Wine runner and prefix from the running processes, using `WINELOADER`, `WINESERVER`, `LD_LIBRARY_PATH`, `WINEPREFIX` or `STEAM_COMPAT_DATA_PATH/pfx`. It checks whether the prefix is `win64` or `win32`.
3. It puts the matching `nvdaControllerClient64.dll`, `nvdaControllerClient32.dll` and `nvdaControllerClient.dll` files in the prefix's Windows system directories. It leaves third-party DLLs alone.
4. Linda starts the helpers needed for the prefix unless they are already connected. On WoW64, `linda_wine_bridge64.exe` starts `linda_wine_helper32.exe` for 32-bit hooks. Under Proton the bridge and Controller Client host run as Wine system processes so they can exit with the game. With other Wine runners, the Controller Client host uses `--stdin-eof`.

### Services and containers

Setup copies helpers to `drive_c/Program Files/Linda/` and installs architecture-specific Controller Client DLLs in `system32` and, for WoW64, `syswow64`. It registers `LindaNcalrpcHost` and, on 64-bit prefixes, `LindaWineBridge` as `SERVICE_AUTO_START` services.

Wine's `services.exe` starts services without the host's environment variables. Linda records configured prefixes in `$XDG_STATE_HOME/linda/wine-prefixes.json` and copies active connection information to `C:\ProgramData\Linda\wine-bridge.json` with mode `0600`. This lets services find the running reader even when a container has its own runtime directory.

For Steam, `linda --wine-exec` runs before `pressure-vessel` enters the container. It makes `$XDG_RUNTIME_DIR/linda` available read-only through `PRESSURE_VESSEL_FILESYSTEMS_RO` and sets `WINE_HOST_XDG_RUNTIME_DIR`. If a prefix exists, it copies the connection information into the prefix and stages the helpers there. For new prefixes it uses `$XDG_CACHE_HOME/linda/wine-bin`.

Unless `PROTON_REMOTE_DEBUG_CMD` is already set, Linda sets it so Proton uses its own Wine binary to run `linda_wine_bridge64.exe --system --with-ncalrpc` or, for a pure 32-bit prefix, `linda_ncalrpc_host32.exe --system`.

## Environment variables

* Use `LINDA_WINE_DIR` or `LINDA_WINE_BIN_DIR` to locate the bridge files in `bin/`, `bin64/` and `bin32/`. An empty value disables lookup.
* Set `LINDA_WINE_BRIDGE=off` to disable the Wine bridge server and discovery.
* Set `LINDA_WINE_BRIDGE_INFO` to a specific `wine-bridge.json` for an isolated test session. This disables host discovery unless you also set `LINDA_WINE_FORCE_DISCOVERY=1`.
* Set `LINDA_WINE_DISABLE_DISCOVERY=1` to keep the bridge server running without host discovery. This is useful for testing automatic service startup.
* `WINE_HOST_XDG_RUNTIME_DIR` points Wine and Proton inside a container to the host's runtime directory.

## Developer reference

From a checkout, run `nix develop . -c make -C wine all` to cross-compile the helpers into `build/wine/bin/`. Set `LINDA_WINE_DIR="$PWD/build/wine"` when running Linda with these files. See [building and testing](building.md) for Meson options and the sandboxed test rig.

* [Host integration](../source/linuxPlatform/wine/) handles discovery, setup, the bridge and browse mode.
* [Wine objects](../source/NVDAObjects/Wine/) implement the `NVDAObject` backend.
* [Linux tests](../tests/linux/) include `test_wine_ipc.py`, `test_wine_controller.py`, `test_wine_a11y.py`, `test_wine_browse.py` and `test_wine_seamless.py`.

# Speech before sign-in with LightDM

This optional integration starts Linda alongside LightDM GTK Greeter or Slick Greeter on X11. It is for a system installation under `/usr`. Your own [desktop startup setting](installation.md#start-linda-when-you-sign-in) is independent.

Linda runs as the greeter user with eSpeak NG and a new private profile. It reports focus changes through AT-SPI and leaves keyboard input to the greeter. Personal settings and add-ons stay out of the login session. The greeter can start even when Linda cannot.

## Check recovery first

Keep a working administrator console available. Install Orca and check that you can start it at the login screen before enabling Linda.

* In [LightDM GTK Greeter](https://github.com/Xubuntu/lightdm-gtk-greeter/blob/master/src/lightdm-gtk-greeter.c), press **F4**. If the greeter has no reader command, configure `reader=orca` in its `[greeter]` settings.
* In [Slick Greeter](https://github.com/linuxmint/slick-greeter/blob/master/src/menubar.vala#L429), press **Super+Alt+S** or use the screen reader control in the accessibility menu.

Check that Orca speaks when focus changes. Leave it installed and turn off automatic Orca startup to avoid two voices.

If Linda is silent at the password prompt, **start Orca using that control**. The wrapper never intercepts Orca, even while Linda is running. If Linda starts speaking again, you may hear both. Disable Linda as described below before the next login.

## Enable the wrapper

Run `sudo lightdm --show-config` and check the effective greeter and wrapper for each seat. The example applies to all seats. Use it only with the supported greeters and the standard distribution session wrapper or no wrapper. Preserve any custom wrapper. Check that neither destination below is already in use.

```sh
/usr/bin/python3 -ISB /usr/lib/linda-gdm/launch.py --verify
```

Continue only if verification succeeds. The wrapper is copied into the system configuration so a running LightDM still finds it during package upgrades and removal.

```sh
templates=/usr/lib/linda-gdm/lightdm
sudo install -D -o root -g root -m 0755 "$templates/linda-lightdm" /etc/lightdm/linda-lightdm &&
sudo install -D -o root -g root -m 0644 "$templates/50-linda.conf" /etc/lightdm/lightdm.conf.d/50-linda.conf
```

Check `sudo lightdm --show-config` again. The effective `greeter-wrapper` should be `/etc/lightdm/linda-lightdm`. Save your work and reboot. LightDM can cache the old wrapper until it restarts. Restarting it from a running desktop can end that session.

## Disable, update or remove

Remove just the entry installed above with `sudo rm /etc/lightdm/lightdm.conf.d/50-linda.conf`. This stops new launches through the wrapper. A reader already running exits with its greeter. Leave `/etc/lightdm/linda-lightdm` in place until after a reboot, even if you uninstall Linda. Once LightDM has restarted without the entry, you can remove the wrapper too.

After an upgrade, compare the installed template and your copy in `/etc/lightdm`. If they differ, review the changes and repeat the wrapper installation step before rebooting.

## Verification

Run the two greeter tests separately from a checkout.

```sh
nix build --no-link .#checks.x86_64-linux.vm-lightdmGtk
nix build --no-link .#checks.x86_64-linux.vm-lightdmSlick
```

The VMs pair real greeters with a silent test reader. Each greeter must still start a stand-in for Orca through its own keyboard shortcut. The [wrapper tests](../tests/linux/test_lightdmGreeter.py) cover fallback, removal, upgrades and command arguments. The [staged installation tests](../tests/linux/test_mesonInstall.py) check the installed reader and its virtual audio output.

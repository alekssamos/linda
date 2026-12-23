# Exercise the real greeter and installed launcher in a disposable display manager.
# A silent stand-in records its startup environment. The installed speech path
# runs separately with a PipeWire monitor in test_mesonInstall.
{ pkgs, tools, slick ? false }:
let
  greeter = if slick then "slick-greeter" else "lightdm-gtk-greeter";
  # Let the real greeter resolve and start its own reader on demand.
  fallback = pkgs.writeShellScriptBin "orca" ''
    echo "$$" > /tmp/ground/orca-started
    exec ${pkgs.coreutils}/bin/sleep 120
  '';
  reader = pkgs.writeTextDir "linda.py" ''
    import os, sys, time
    def main():
        assert os.getuid() != 0
        assert sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
        assert sys.argv[1:] == ["--session-greeter"]
        assert os.environ["XDG_SESSION_CLASS"] == "greeter"
        assert os.environ["DBUS_SESSION_BUS_ADDRESS"]
        assert os.environ["DISPLAY"]
        assert os.environ["XDG_RUNTIME_DIR"]
        with open("/tmp/ground/linda-started", "w") as status:
            status.write(str(os.getpid()))
        time.sleep(240)
  '';
  # The Nix store can be group writable. Stage root-owned files in /usr,
  # exactly as the production launcher's checks require for a distribution install.
  runtimePython = pkgs.runCommand "greeter-python" { } ''
    cp -L ${pkgs.python3}/bin/python3 "$out"
  '';
  launcher = pkgs.replaceVars ../../../linux/gdm/launch.py.in {
    PYTHON = "'/usr/bin/python3'";
    APP = "'/usr/share/greeter-reader'";
    IMPORTS = "[]";
    RESOURCES = "[]";
  };
in
pkgs.testers.runNixOSTest {
  name = "linda-login-${greeter}";
  nodes.machine = { lib, ... }: {
    imports = [ (import ./guest.nix { inherit tools; }) ];
    services.displayManager.autoLogin.enable = lib.mkForce false;
    services.displayManager.autoLogin.user = lib.mkForce null;
    systemd.services.ground-record-evdev.enable = lib.mkForce false;
    services.xserver.displayManager.lightdm = {
      greeters.slick.enable = slick;
      greeters.gtk.extraConfig = lib.mkIf (!slick) "reader=${fallback}/bin/orca";
      extraSeatDefaults = "greeter-wrapper=/etc/lightdm/linda-lightdm";
    };
    environment.systemPackages = [ pkgs.dbus fallback ];
    environment.etc."lightdm/linda-lightdm" = {
      source = ../../../linux/lightdm/linda-lightdm;
      mode = "0755";
    };
    environment.etc."lightdm/lightdm.conf.d/50-linda.conf".mode = "0644";
    environment.etc."lightdm/lightdm.conf.d/50-linda.conf".source = ../../../linux/lightdm/50-linda.conf;
    systemd.tmpfiles.rules = [
      "C /usr/bin/python3 0755 root root - ${runtimePython}"
      "C /usr/share/greeter-reader 0755 root root - ${reader}"
      "C /usr/lib/linda-gdm/launch.py 0644 root root - ${launcher}"
    ];
  };
  globalTimeout = 240;
  testScript = ''
    from datetime import timedelta

    machine.start()
    machine.wait_for_unit("graphical.target")
    machine.succeed("/usr/bin/python3 -ISB /usr/lib/linda-gdm/launch.py --verify")
    check = "pgrep -u lightdm -f '${greeter}'"
    marker = "/tmp/ground/linda-started"
    with subtest("A silent reader does not block the greeter"):
        machine.wait_until_succeeds(check, timeout=timedelta(seconds=45))
        machine.wait_until_succeeds("test -s " + marker, timeout=timedelta(seconds=30))
        pid = machine.succeed("cat " + marker).strip()
        machine.succeed("kill -0 " + pid)
        machine.succeed(check)
    with subtest("The greeter can still launch Orca while Linda is silent"):
        fallback = "/tmp/ground/orca-started"
        machine.fail("test -e " + fallback)
        # A running greeter may still be preparing the login window.
        for _ in range(5):
            machine.send_key("${if slick then "meta_l-alt-s" else "f4"}")
            machine.sleep(duration=timedelta(seconds=2))
            if machine.execute("test -s " + fallback)[0] == 0:
                break
        machine.succeed("kill -0 $(cat " + fallback + ")")
        machine.succeed("kill -0 " + pid)
        machine.succeed(check)
    with subtest("Ending the greeter stops the reader"):
        machine.succeed("systemctl stop display-manager")
        machine.wait_until_fails("kill -0 " + pid, timeout=timedelta(seconds=15))
    with subtest("LightDM can reuse a cached wrapper after disabling Linda"):
        machine.succeed("rm " + marker + " /etc/lightdm/lightdm.conf.d/50-linda.conf")
        machine.succeed("systemctl start display-manager")
        machine.wait_until_succeeds(check, timeout=timedelta(seconds=45))
        machine.sleep(duration=timedelta(seconds=2))
        machine.succeed(check)
        machine.fail("test -e " + marker)
  '';
}

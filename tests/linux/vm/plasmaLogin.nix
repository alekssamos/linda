# Exercise the packaged user units in a real Plasma Login Manager session.
# Silent stand-ins let the test simulate a running reader which cannot speak, and
# a launch failure. The installed reader and its audio run in test_mesonInstall.
{ pkgs, tools }:
let
  units = ../../../linux/plasmalogin;
  reader = pkgs.writeText "silent-reader.py" ''
    import os
    from pathlib import Path
    import signal
    import sys
    assert sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
    assert sys.argv[1:] == ["--session-greeter"]
    assert os.getuid() != 0
    assert os.environ["XDG_SESSION_CLASS"] == "greeter"
    assert os.environ["XDG_SESSION_TYPE"] == "wayland"
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    (runtime / "linda-ready").write_text(str(os.getpid()))
    if Path("/run/fail-reader").exists():
        sys.exit(1)
    signal.pause()
  '';
  fallback = pkgs.writeShellScript "fallback-reader" ''
    test -d "$XDG_RUNTIME_DIR" || exit 1
    test "$XDG_SESSION_CLASS" = greeter || exit 1
    test "$XDG_SESSION_TYPE" = wayland || exit 1
    test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" || exit 1
    pid=$(${pkgs.coreutils}/bin/cat "$XDG_RUNTIME_DIR/linda-ready") || exit 1
    test ! -d "/proc/$pid" || exit 1
    exec ${pkgs.coreutils}/bin/sleep infinity
  '';
in
pkgs.testers.runNixOSTest {
  name = "linda-plasma-login";
  nodes.machine = { lib, ... }: {
    imports = [ (import ./guestPlasma.nix { inherit tools; }) ];
    services.displayManager.autoLogin.enable = lib.mkForce false;
    services.displayManager.autoLogin.user = lib.mkForce null;
    systemd.services.ground-record-evdev.enable = lib.mkForce false;
    systemd.tmpfiles.rules = [
      "L /usr/bin/python3 - - - - ${pkgs.python3}/bin/python3"
      "L /usr/lib/linda-gdm/launch.py - - - - ${reader}"
      "L /usr/bin/orca - - - - ${fallback}"
      "L /run/systemd/user/linda-plasma.service - - - - ${units}/linda-plasma.service"
      "L /run/systemd/user/linda-plasma-orca.service - - - - ${units}/linda-plasma-orca.service"
      "L /run/systemd/user/plasma-login-wayland.target.d/50-linda.conf - - - - ${units}/50-linda.conf"
    ];
  };
  globalTimeout = 360;
  testScript = ''
    machine.start()
    machine.wait_for_unit("graphical.target")
    ctl = "systemctl --user --machine=plasmalogin@.host "
    login = "plasma-login-wayland.target"
    reader = "linda-plasma.service"
    fallback = "linda-plasma-orca.service"
    ready = "/run/user/$(id -u plasmalogin)/linda-ready"

    def greeter():
        machine.wait_until_succeeds(ctl + "is-active " + login)
        machine.succeed(ctl + "is-active plasma-login.service")

    def restart():
        # Plasma Login Manager limits itself to two starts in 30 seconds. Simulate
        # separate visits to the greeter without disabling the real start limit.
        machine.succeed("systemctl stop plasmalogin.service")
        machine.succeed("systemctl reset-failed plasmalogin.service")
        machine.succeed("systemctl start plasmalogin.service")
        greeter()

    with subtest("Off by default"):
        greeter()
        machine.fail(ctl + "is-active " + reader)
        machine.fail(ctl + "is-active " + fallback)
        machine.fail("test -e " + ready)

    with subtest("An administrator can replace a live but silent reader"):
        machine.succeed("touch /etc/linda-plasma-enabled")
        restart()
        machine.wait_until_succeeds("test -s " + ready)
        machine.succeed(ctl + "is-active " + reader)
        machine.succeed(ctl + "start " + fallback)
        machine.fail(ctl + "is-active " + reader)
        machine.succeed(ctl + "is-active " + fallback)
        machine.succeed(ctl + "is-active plasma-login.service")

    with subtest("A failed reader starts the fallback and leaves the login screen usable"):
        machine.succeed("touch /run/fail-reader")
        restart()
        machine.wait_until_succeeds(ctl + "is-active " + fallback)
        machine.fail(ctl + "is-active " + reader)
        machine.succeed(ctl + "is-active plasma-login.service")

    with subtest("Removing the opt-in leaves the next greeter alone"):
        machine.succeed("rm /etc/linda-plasma-enabled /run/fail-reader")
        restart()
        machine.fail(ctl + "is-active " + reader)
        machine.fail(ctl + "is-active " + fallback)

    with subtest("A missing reader does not break login"):
        machine.succeed("touch /etc/linda-plasma-enabled")
        machine.succeed("rm /usr/lib/linda-gdm/launch.py /usr/bin/orca")
        restart()
        machine.wait_until_succeeds(ctl + "is-failed " + reader)
        machine.fail(ctl + "is-active " + fallback)
        machine.succeed(ctl + "is-active plasma-login.service")
  '';
}

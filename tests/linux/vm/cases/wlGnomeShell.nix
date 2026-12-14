# The helper; notify-send and secret-tool; a Python with GLib's D-Bus, which runs the recorder the case
# hands it; pkexec, with alice the administrator polkit asks for, so that it raises gnome-shell's own
# authentication dialog for her password; a document for browse mode below the lock; and no idle lock
# of GNOME's own in the middle of the case.
{ pkgs, lib, ... }:

let
  python = pkgs.python3.withPackages (ps: [ ps.pygobject3 ]);
in
{
  imports = [ ../keyd.nix ];
  environment.systemPackages = [
    pkgs.firefox
    pkgs.libnotify
    pkgs.libsecret
    (pkgs.writeShellScriptBin "ground-shell-python" ''
      export GI_TYPELIB_PATH=${
        lib.makeSearchPath "lib/girepository-1.0" [
          pkgs.glib.out
          pkgs.gobject-introspection
        ]
      }
      exec ${python.interpreter} "$@"
    '')
  ];
  security.polkit = {
    adminIdentities = [ "unix-user:alice" ];
    enablePkexecWrapper = true;
  };
  programs.dconf.profiles.user.databases = [
    {
      settings."org/gnome/desktop/session".idle-delay = lib.gvariant.mkUint32 0;
    }
  ];
}

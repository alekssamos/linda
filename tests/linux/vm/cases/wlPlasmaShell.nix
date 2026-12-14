# The helper; notify-send; a Python with GLib's D-Bus, which runs the recorder the case hands it;
# pkexec, with alice the administrator polkit asks for, so that it raises Plasma's authentication agent
# for her password; and a document for browse mode below the lock. The guest's kscreenlockerrc already
# keeps the locker from locking by itself.
{ pkgs, lib, ... }:

let
  python = pkgs.python3.withPackages (ps: [ ps.pygobject3 ]);
in
{
  imports = [ ../keyd.nix ];
  environment.systemPackages = [
    pkgs.firefox
    pkgs.libnotify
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
}

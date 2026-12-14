# The helper limited to the group linda, which the session's user starts outside and the case adds her
# to; the session's user signed in by herself on any text console switched to, so that a session of
# hers other than the X one can be put in front; and a polkit rule that decides nothing and logs, for
# each question linda-keyd puts, the unit polkit found for the process, which it looks up only by a
# pidfd it was given. The rule logs through logger, since polkitd's own log of a rule goes to its
# standard error, which the unit's --no-debug sends to /dev/null. The pidfd race itself is
# ground-pidfd-race, in tools.nix.
{ pkgs, ... }:

{
  imports = [ ../keyd.nix ];
  services.linda-keyd.allowedGroup = "linda";
  users.groups.linda = { };
  services.getty.autologinUser = "alice";
  security.polkit.extraConfig = ''
    polkit.addRule(function (action, subject) {
      if (action.id == "io.github.mudb0y.linda.keyd.capture") {
        polkit.spawn([
          "${pkgs.util-linux}/bin/logger",
          "--tag",
          "ground-polkit",
          "ground: process " + subject.pid + " is in unit " + subject.system_unit,
        ]);
      }
    });
  '';
}

# The key capture tests, each a NixOS test whose guest has a real kernel keyboard path: one flake
# check, vm-NAME, for each file NAME.py in cases/; vm, which builds every case of the X guest; and
# vm-wayland, which builds every case of a Wayland guest.
{
  pkgs,
  lib,
  linda,
  # The flake's NixOS module for linda-keyd, in every guest; a case turns the helper on in its own
  # module, through keyd.nix.
  keydModule ? { },
  # Packages of the flake a case's module installs in its guest, by name.
  guestPackages ? { },
}:

let
  tools = pkgs.callPackage ./tools.nix { };

  # The package as it is, with the test hooks laid beside its source as they are in a checkout, so
  # that LINDA_TEST_HOOKS_DIR gives it the transcript synth as it gives the tests under tests/linux.
  # The package installs an inert linuxPlatform/testHooks.py, so the checkout's takes its place here,
  # and share/tests/linux stands beside share/linda, the program's directory, as tests/linux stands
  # beside source/ in a checkout, which is when that module honours the variable. Nothing is built
  # again: the source is linked, and only the launchers are copied, with the package's own path in
  # them made this one's, which has the same length because the name is the same.
  lindaWithHooks = pkgs.runCommand linda.name { nativeBuildInputs = [ pkgs.python3 ]; } ''
    hooks=$out/share/linda/tests/linux/testHooks
    mkdir -p $out/bin $hooks
    ln -s ${linda}/lib $out/lib
    for entry in ${linda}/share/*; do
      [ "''${entry##*/}" = linda ] || ln -s "$entry" $out/share/
    done
    for entry in ${linda}/share/linda/*; do
      [ "''${entry##*/}" = linuxPlatform ] || ln -s "$entry" $out/share/linda/
    done
    mkdir $out/share/linda/linuxPlatform $out/share/tests
    for entry in ${linda}/share/linda/linuxPlatform/*; do
      [ "''${entry##*/}" = testHooks.py ] || ln -s "$entry" $out/share/linda/linuxPlatform/
    done
    cp ${../../../source/linuxPlatform/testHooks.py} $out/share/linda/linuxPlatform/testHooks.py
    ln -s ../linda/tests/linux $out/share/tests/linux
    cp -r ${../synthDrivers} $hooks/synthDrivers
    cp -r ${../fixtures/globalPlugins} $hooks/globalPlugins
    for launcher in ${linda}/bin/* ${linda}/bin/.*-wrapped; do
      python3 - "$launcher" $out/bin/''${launcher##*/} ${linda} $out <<'EOF'
    import os, sys
    source, target, old, new = sys.argv[1:]
    assert len(old) == len(new), (old, new)
    data = open(source, "rb").read()
    assert old.encode() in data, f"{source} does not name {old}"
    open(target, "wb").write(data.replace(old.encode(), new.encode()))
    os.chmod(target, 0o555)
    EOF
    done
  '';

  caseFiles = lib.attrNames (builtins.readDir ./cases);
  caseNames = map (lib.removeSuffix ".py") (lib.filter (lib.hasSuffix ".py") caseFiles);
  caseModules = lib.genAttrs (map (lib.removeSuffix ".nix") (lib.filter (lib.hasSuffix ".nix") caseFiles)) (
    name: ./cases + "/${name}.nix"
  );

  # A case's guest is chosen by its name: one beginning wl boots the Wayland guest its prefix names,
  # and every other case boots guest.nix, the X session.
  waylandGuests = {
    wlGnome = ./guestGnome.nix;
    wlPlasma = ./guestPlasma.nix;
  };
  isWayland = lib.hasPrefix "wl";
  guestOf =
    name:
    let
      prefix = lib.findFirst (prefix: lib.hasPrefix prefix name) null (lib.attrNames waylandGuests);
    in
    if !isWayland name then
      ./guest.nix
    else if prefix != null then
      waylandGuests.${prefix}
    else
      throw "the case ${name} names no Wayland guest: its name must begin with one of ${lib.concatStringsSep ", " (lib.attrNames waylandGuests)}";

  # The Wayland cases' shared code, wl/, as the package wl.
  loadWayland = ''
    spec = importlib.util.spec_from_file_location(
        "wl", "${./wl}/__init__.py", submodule_search_locations=["${./wl}"]
    )
    wl = importlib.util.module_from_spec(spec)
    sys.modules["wl"] = wl
    spec.loader.exec_module(wl)
  '';

  check =
    name:
    pkgs.testers.runNixOSTest {
      name = "linda-keys-${name}";
      # A case that needs more in its guest, such as a service, says so in cases/NAME.nix, a NixOS
      # module that is given guestPackages.
      nodes.machine = {
        imports = [
          (import (guestOf name) { inherit tools; })
          keydModule
        ]
        ++ lib.optional (caseModules ? ${name}) caseModules.${name};
        _module.args.guestPackages = guestPackages // {
          linda = lindaWithHooks;
        };
      };
      # The driver's type check cannot follow ground, which the script loads from the store.
      skipTypeCheck = true;
      # A desktop shell's guest takes minutes longer to boot than the X one.
      globalTimeout = if isWayland name then 1500 else 900;
      testScript = ''
        # Each file by its own path, so that a change to one case runs that case again and no other.
        import importlib.util
        import sys
        spec = importlib.util.spec_from_file_location("ground", "${./ground.py}")
        ground = importlib.util.module_from_spec(spec)
        sys.modules["ground"] = ground
        spec.loader.exec_module(ground)
      ''
      + lib.optionalString (isWayland name) loadWayland
      + ''
        ground.main(
            machine,
            subtest,
            "${./cases + "/${name}.py"}",
            "${lindaWithHooks}",
            "${../synthDrivers/_transcriptRecords.py}",
            "${../harness.py}",
        )
      '';
    };

  checks = lib.genAttrs caseNames check;
in
lib.mapAttrs' (name: value: lib.nameValuePair "vm-${name}" value) checks
// {
  vm-plasmaLogin = import ./plasmaLogin.nix { inherit pkgs tools; };
  vm = pkgs.linkFarm "linda-keys-vm" (lib.filterAttrs (name: _: !isWayland name) checks);
  vm-wayland = pkgs.linkFarm "linda-keys-vm-wayland" (lib.filterAttrs (name: _: isWayland name) checks);
  vm-lightdmGtk = import ./lightdmLogin.nix { inherit pkgs tools; };
  vm-lightdmSlick = import ./lightdmLogin.nix { inherit pkgs tools; slick = true; };
  linda-with-test-hooks = lindaWithHooks;
}

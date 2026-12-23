# MathCATForC runtime

[DAISY's MathCATForC](https://github.com/daisy/MathCATForC/tree/v0.7.2) provides the C interface to MathCAT 0.7.2, the release used by NVDA 2026.3.1. The runtime package owns the shared library, both licences and the matching MathCAT rules. Its build uses Cargo independently of Linda. A distribution can build the package once for all Python versions.

Run `nix build .#mathcat-for-c` or use the [OBS recipe](../obs/mathcat-for-c.spec.in). Both use the revision and archive checksum in [source.json](source.json), this directory's Cargo.lock and the same [patch](catch-panics.patch). Keep the patch until upstream handles panics at the C interface. An unwinding panic in a MathCAT operation would otherwise abort the screen reader. The patch forwards it to the existing GetError function and includes a regression test.

For a separate native package, unpack the verified upstream archive, copy Cargo.lock into its root, then run these commands from that root. Set `recipe` to the absolute path of this directory and `DESTDIR` to an empty staging directory. Adjust the library directory for your distribution.

```sh
patch -p1 < "$recipe/catch-panics.patch"
mkdir -p .cargo
cargo vendor --locked --versioned-dirs vendor > .cargo/config.toml
cargo build --frozen --release
cargo test --frozen --release --lib
sh "$recipe/install.sh" target/release/liblibmathcat_c.so vendor/mathcat-0.7.2 \
  "${DESTDIR:?}/usr/lib" "$DESTDIR/usr/share"
```

Only the source download and vendoring need network access. The installer takes the rules from the same locked crate as the library and omits the upstream test language. It gives Cargo's `liblibmathcat_c.so` a versioned filename because the upstream C interface can change. When updating, check the exported functions and their ownership rules, update the versioned paths and dependency constraints, then test speech, braille, navigation and invalid input.

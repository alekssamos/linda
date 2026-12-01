//! `pw_buffer` gained a `time` field, the graph time of the cycle that produced the buffer, in
//! PipeWire 1.6.5. The bindings are generated from the headers installed at build time, so the
//! field exists only when those are new enough; the monitor reads it then and falls back to the
//! stream's own graph time otherwise. What the packaging builds against is older than that
//! (Debian 12's 0.3.65).

use std::process::Command;

fn main() {
    println!("cargo::rerun-if-changed=build.rs");
    println!("cargo::rustc-check-cfg=cfg(linda_pw_buffer_time)");
    let Some(version) = libpipewire_version() else {
        return;
    };
    let mut parts = version.split('.').map(|part| {
        part.chars()
            .take_while(char::is_ascii_digit)
            .collect::<String>()
            .parse::<u32>()
            .unwrap_or(0)
    });
    let (major, minor, micro) = (
        parts.next().unwrap_or(0),
        parts.next().unwrap_or(0),
        parts.next().unwrap_or(0),
    );
    if (major, minor, micro) >= (1, 6, 5) {
        println!("cargo::rustc-cfg=linda_pw_buffer_time");
    }
}

/// The version of the headers the bindings were generated from: `pipewire-sys` probes them with
/// `pkg-config` too.
fn libpipewire_version() -> Option<String> {
    let pkg_config = std::env::var_os("PKG_CONFIG").unwrap_or_else(|| "pkg-config".into());
    let output = Command::new(pkg_config)
        .args(["--modversion", "libpipewire-0.3"])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    Some(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

"""Check the configured install from a directory independent of the desktop rig."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main(meson: str, build: Path) -> None:
	def run(*args: str) -> str:
		done = subprocess.run(
			[meson, *args],
			env={key: value for key, value in os.environ.items() if key != "DESTDIR"},
			capture_output=True,
			text=True,
			check=False,
		)
		if done.returncode:
			raise RuntimeError(done.stderr or done.stdout)
		return done.stdout

	options = {
		option["name"]: option["value"]
		for option in json.loads(run("introspect", "--buildoptions", str(build)))
	}
	prefix = Path(options["prefix"])
	appDir = prefix / options["datadir"] / "linda"
	command = prefix / options["bindir"] / "linda"
	localeDir = prefix / options["localedir"]
	installed = set(json.loads(run("introspect", "--installed", str(build))).values())
	assert str(appDir / "linda.py") in installed
	assert str(command) in installed
	assert str(localeDir / "sq/LC_MESSAGES/linda.mo") in installed

	with tempfile.TemporaryDirectory(prefix="linda-stage-") as temporary:
		stage = Path(temporary)

		def staged(path: Path) -> Path:
			return stage / path.relative_to("/")

		privateApp = staged(appDir)
		privateApp.mkdir(parents=True)
		sentinel = privateApp / "unmanaged"
		sentinel.write_text("keep me", encoding="utf-8")
		run("install", "-C", str(build), "--no-rebuild", "--destdir", str(stage))
		assert sentinel.read_text(encoding="utf-8") == "keep me"
		assert (privateApp / "linda.py").is_file()
		assert (privateApp / "libmathcat_py.py").is_file()
		assert not list(privateApp.rglob("*.pyc"))
		assert not list(privateApp.rglob("*.po"))
		assert not (privateApp / "userConfig").exists()
		assert (staged(localeDir) / "sq/LC_MESSAGES/linda.mo").stat().st_size > 0
		launcher = staged(command).read_text(encoding="utf-8")
		assert str(build) not in launcher
		assert "/.venv/" not in launcher
		hooks = (privateApp / "linuxPlatform/testHooks.py").read_text(encoding="utf-8")
		assert "LINDA_TEST_HOOKS_DIR" not in hooks

		gdmHelper = staged(Path("/usr/lib/linda-gdm/linda-set-gdm-autostart"))
		assert gdmHelper.is_file() == (
			prefix == Path("/usr") and prefix / options["datadir"] == Path("/usr/share")
		)
		if gdmHelper.is_file():
			for name in ("gdmAutostart.py", "gdmSupervisor.py", "installPaths.py"):
				module = privateApp / "linuxPlatform" / name
				assert module.is_file()
				assert not module.stat().st_mode & 0o022
			guard = gdmHelper.with_name("launch.py")
			compile(guard.read_bytes(), str(guard), "exec")
			assert not guard.stat().st_mode & 0o022


if __name__ == "__main__":
	main(sys.argv[1], Path(sys.argv[2]))

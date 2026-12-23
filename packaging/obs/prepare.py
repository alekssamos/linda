"""Prepare the OBS source directories from a configured Git checkout without uploading them."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def snapshot(timestamp: int, revision: str) -> str:
	"""Use the same sortable UTC commit date and abbreviated hash as the standalone helper."""
	return f"{datetime.fromtimestamp(timestamp, UTC):%Y%m%d%H%M%S}.{revision}"


def pythonSources(destination: Path) -> None:
	"""Fetch only source distributions and check them against the repository's lock file."""
	spec = HERE / "linda-python.spec"
	text = spec.read_text(encoding="utf-8")
	version = re.search(r"^Version:\s+(\S+)", text, re.MULTILINE).group(1)
	shutil.copyfile(spec, destination / spec.name)
	lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
	for name in ("wxpython", "detect-secrets"):
		package = next(package for package in lock["package"] if package["name"] == name)
		source = package["sdist"]
		archive = destination / Path(source["url"]).name
		if archive.name not in text.replace("%{version}", version):
			raise ValueError(f"{spec.name} needs updating for {archive.name}")
		subprocess.run(["curl", "-fLsS", "-o", archive, source["url"]], check=True)
		with archive.open("rb") as stream:
			digest = hashlib.file_digest(stream, "sha256").hexdigest()
		if source["hash"] != f"sha256:{digest}":
			raise ValueError(f"{archive.name} does not match uv.lock")


def mathcatSources(destination: Path) -> None:
	"""Build the C library and its rules from a separate upstream archive and lock file."""
	package = ROOT / "packaging/mathcat"
	source = json.loads((package / "source.json").read_text(encoding="utf-8"))
	version, revision = source["version"], source["revision"]
	template = (HERE / "mathcat-for-c.spec.in").read_text(encoding="utf-8")
	spec = template.replace("@VERSION@", version).replace("@REVISION@", revision)
	(destination / "mathcat-for-c.spec").write_text(spec, encoding="utf-8")
	for name in ("Cargo.lock", "install.sh", "catch-panics.patch"):
		shutil.copyfile(package / name, destination / name)
	archive = destination / f"MathCATForC-{version}.tar.gz"
	url = f"https://codeload.github.com/daisy/MathCATForC/tar.gz/{revision}"
	subprocess.run(["curl", "-fLsS", "-o", archive, url], check=True)
	with archive.open("rb") as stream:
		if hashlib.file_digest(stream, "sha256").hexdigest() != source["sha256"]:
			raise ValueError(f"{archive.name} does not match the pinned MathCATForC source")
	with tempfile.TemporaryDirectory() as work:
		subprocess.run(["tar", "-xf", archive, "--strip-components=1", "-C", work], check=True)
		shutil.copyfile(package / "Cargo.lock", Path(work) / "Cargo.lock")
		vendorCrates(destination, Path(work) / "Cargo.toml")


def lindaSources(destination: Path, build: Path) -> None:
	"""Ship Meson's prebuilt documentation and Cargo's locked crates for the offline worker."""
	commit = subprocess.check_output(["git", "log", "-1", "--format=%ct %h"], cwd=ROOT, text=True)
	timestamp, revision = commit.split()
	subprocess.run(["meson", "dist", "-C", build, "--no-tests", "--formats", "gztar"], check=True)
	project = json.loads(subprocess.check_output(["meson", "introspect", "--projectinfo", build]))
	version = project["version"]
	archive = build / "meson-dist" / f"linda-{version}.tar.gz"
	shutil.copyfile(archive, destination / archive.name)
	template = (HERE / "linda.spec.in").read_text(encoding="utf-8")
	spec = template.replace("@VERSION@", version).replace("@SNAPSHOT@", snapshot(int(timestamp), revision))
	(destination / "linda.spec").write_text(spec, encoding="utf-8")
	vendorCrates(destination, ROOT / "engine/Cargo.toml")


def vendorCrates(destination: Path, manifest: Path) -> None:
	with tempfile.TemporaryDirectory() as work:
		subprocess.run(
			[
				"cargo",
				"vendor",
				"--locked",
				"--versioned-dirs",
				"--manifest-path",
				manifest,
				Path(work) / "vendor",
			],
			check=True,
		)
		subprocess.run(
			[
				"tar",
				"--sort=name",
				"--owner=0",
				"--group=0",
				"--mtime=@0",
				"--zstd",
				"-cf",
				destination / "vendor.tar.zst",
				"vendor",
			],
			cwd=work,
			check=True,
		)


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("output", type=Path, help="a new directory outside the tracked sources")
	parser.add_argument("--build-dir", type=Path, default=ROOT / "build")
	args = parser.parse_args()
	build = args.build_dir.resolve()
	files = json.loads(subprocess.check_output(["meson", "introspect", "--buildsystem-files", build]))
	if str(ROOT / "meson.build") not in files or str(ROOT / "source/meson.build") not in files:
		parser.error(f"{build} must be a full Linda build of {ROOT}")
	output = args.output.resolve()
	if output.exists():
		parser.error(f"{output} already exists")
	output.parent.mkdir(parents=True, exist_ok=True)
	with tempfile.TemporaryDirectory(dir=output.parent) as temp:
		stage = Path(temp) / "sources"
		(stage / "linda").mkdir(parents=True)
		(stage / "linda-python").mkdir()
		(stage / "mathcat-for-c").mkdir()
		mathcatSources(stage / "mathcat-for-c")
		pythonSources(stage / "linda-python")
		lindaSources(stage / "linda", build)
		stage.rename(output)


if __name__ == "__main__":
	main()

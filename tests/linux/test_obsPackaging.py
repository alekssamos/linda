"""Inspect the offline sources made by packaging/obs/prepare.py, without fetching or installing them."""

import hashlib
import json
import os
import re
import runpy
import subprocess
import tarfile
import tomllib
from pathlib import Path

import harness
import pytest

ROOT = harness.ROOT
SOURCES = "LINDA_OBS_SOURCES"
pytestmark = pytest.mark.needsVariable(SOURCES)


def test_privateModuleSourcesMatchTheLockAndSpec():
	directory = Path(os.environ[SOURCES]) / "linda-python"
	spec = (directory / "linda-python.spec").read_text(encoding="utf-8")
	locked = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
	packages = {p["name"]: p for p in locked["package"]}
	version = re.search(r"^Version:\s+(\S+)", spec, re.MULTILINE).group(1)
	for name in ("wxpython", "detect-secrets"):
		source = packages[name]["sdist"]
		archive = directory / Path(source["url"]).name
		assert archive.name in spec.replace("%{version}", version)
		with archive.open("rb") as stream:
			assert "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest() == source["hash"]


def test_sourceArchiveIncludesTheGuidesAndMatchesTheSpec():
	directory = Path(os.environ[SOURCES]) / "linda"
	fields = runpy.run_path(str(ROOT / "source" / "buildVersion.py"))
	version = "{version_year}.{version_major}.{version_minor}".format_map(fields)
	spec = (directory / "linda.spec").read_text(encoding="utf-8")
	for requirement in ("BuildRequires", "Requires"):
		assert re.search(rf"^{requirement}:\s+mathcat-for-c = 0\.7\.2$", spec, re.MULTILINE)
	assert f"%define upstream_version {version}\n" in spec
	assert re.search(r"^Version:\s+%\{upstream_version\}\+git\d{14}\.[0-9a-f]{7,}$", spec, re.MULTILINE)
	with tarfile.open(directory / f"linda-{version}.tar.gz") as archive:
		for language in ("en", "pl"):
			assert archive.getmember(f"linda-{version}/user_docs-built/{language}/userGuide.html").size
		for component in ("pwsink", "mirror", "vbufengine", "keyd", "bench"):
			assert archive.getmember(f"linda-{version}/engine/{component}/meson.build").size
		assert not any(
			path.startswith(f"linda-{version}/engine/") and path.endswith((".rs", "Cargo.toml", "Cargo.lock"))
			for path in archive.getnames()
		)
	assert not (directory / "vendor.tar.zst").exists()
	assert not re.search(r"^BuildRequires:\s+(cargo|rust|libclang\d*)\b", spec, re.MULTILINE)
	assert "vendor.tar.zst" not in spec


def test_mathcatIsAnIndependentSourcePackage():
	directory = Path(os.environ[SOURCES]) / "mathcat-for-c"
	package = ROOT / "packaging/mathcat"
	source = json.loads((package / "source.json").read_text(encoding="utf-8"))
	spec = (directory / "mathcat-for-c.spec").read_text(encoding="utf-8")
	assert source["revision"] in spec
	assert re.search(r"^Version:\s+(\S+)", spec, re.MULTILINE).group(1) == source["version"]
	for name in ("Cargo.lock", "install.sh", "catch-panics.patch"):
		assert (directory / name).read_bytes() == (package / name).read_bytes()
	with (directory / f"MathCATForC-{source['version']}.tar.gz").open("rb") as stream:
		assert hashlib.file_digest(stream, "sha256").hexdigest() == source["sha256"]


def test_mathcatVendoredCratesMatchTheLock():
	vendor = Path(os.environ[SOURCES]) / "mathcat-for-c" / "vendor.tar.zst"
	lock = tomllib.loads((ROOT / "packaging/mathcat/Cargo.lock").read_text(encoding="utf-8"))
	crates = {p["name"] for p in lock["package"]}
	assert "mathcat" in crates
	assert "linda-mathcat" not in crates
	expected = {
		f"vendor/{p['name']}-{p['version']}/.cargo-checksum.json": p["checksum"]
		for p in lock["package"]
		if "source" in p
	}
	with subprocess.Popen(["zstd", "-dc", vendor], stdout=subprocess.PIPE) as process:
		with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
			found = {
				entry.name: json.load(archive.extractfile(entry))["package"]
				for entry in archive
				if entry.name.endswith("/.cargo-checksum.json")
			}
		assert process.wait(timeout=10) == 0
	assert found == expected

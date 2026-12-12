"""Inert test hook entry points for installed Linda."""


def install() -> list[str]:
	return []


def keydSocketPath() -> str | None:
	return None


def captureDelay() -> int:
	return 0

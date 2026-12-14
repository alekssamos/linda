"""Admission against the real logind and polkit, in one boot, with the helper limited to the group linda
by services.linda-keyd.allowedGroup, as keydAdmission.nix sets it, and the session's user outside it.

While she is outside the group, a program of the session in front is turned away by polkit, by the
module's own rule, and nothing is grabbed. Once she is added the same kind of program is welcomed,
without signing in again, and a process of another user, or of root, is still turned away. From then
on the group's rule leaves her to the action's own defaults, which the rest holds the helper to, in
this order:

- A process of the X session in front is welcomed, as the session logind names; so is a process of
  the same user started by the user's systemd manager, which is in no session at all, as Linda is when
  a desktop starts it that way. A caller that says nothing in time, or speaks another version, is
  turned away, and a welcomed client that breaks the protocol is dropped.
- The journal names an admitted client by its comm, the program it was started as and the systemd
  unit or scope it runs in, for a program of the X session and for one of the user's systemd manager,
  before it says the client was admitted. Nothing of the keys the client then hears and decides
  reaches the journal.
- A caller in a scope named as flatpak names its apps', or as snapd names its snaps', is refused as not
  authorized before logind or polkit is asked, and nothing is grabbed. Only the last part of the
  control group path counts, so a scope whose name merely holds the same words, or that sits in slices
  named with them, is welcomed as any program of the user's is.
- Admission judges the very process that connected, by the pidfd the helper takes as it accepts the
  connection. In the race guest/pidfdRace.py runs, a process of the X session connects and ends,
  leaving the connection to a child of its own; its number is then given to another process of the
  same session and user, and only then does the connection say HELLO. Asked by number alone, logind,
  polkit and /proc would all describe that other process, which the helper would admit; it turns the
  caller away as ended, asking neither. The same caller still there when it says HELLO is welcomed,
  and polkit finds its unit by the pidfd the helper gave it, which polkit can only do with a pidfd.
- Once she has signed in on a text console and switched to it, a process of her X session, which is
  then not the one in front, is turned away, and nothing is grabbed meanwhile. A process of her systemd
  manager, in no session, is welcomed as of the session in front, her text console's, since the helper
  judges such a process by its user's session in front once her graphical one is not (issue #168).
  Back in front, the X session's process is welcomed. This comes last, as it leaves her text session
  behind.

Only one client is admitted at a time, so each subtest closes the client it was welcomed with.
"""

import json
import re
import shlex
import struct
from typing import TYPE_CHECKING

from ground import KEYD_CLIENT, KEYD_DIRECTORY, USER, KeydClient

if TYPE_CHECKING:
	from ground import FakeKeyboard, Ground, Mark

UHID = "Ground uhid keyboard"
#: The rule services.linda-keyd.allowedGroup adds, as nix/keyd-module.nix writes it for the group.
GROUP_RULE = 'subject.isInGroup("linda")'
SYSTEMD_RUN = "/run/current-system/sw/bin/systemd-run"
CLIENT_LINE = re.compile(
	r'^linda-keyd: process (?P<pid>\d+) is "(?P<comm>[^"]*)", run as "(?P<program>[^"]*)", in "(?P<unit>[^"]*)"$'
)
RACE = "/run/current-system/sw/bin/ground-pidfd-race"
#: The tag keydAdmission.nix's polkit rule logs under.
POLKIT_TAG = "ground-polkit"


class ScopedClient(KeydClient):
	"""A client the X session starts in a scope of its user's systemd manager, as a desktop starts a
	Flatpak app."""

	def __init__(self, ground: "Ground", name: str, *options: str) -> None:
		self.ground = ground
		self.name = name
		self.how = "scope"
		self.unit = ""
		ground.start(
			f"keyd-{name}",
			[
				SYSTEMD_RUN,
				"--user",
				"--scope",
				"--quiet",
				"--collect",
				*options,
				"--",
				KEYD_CLIENT,
				"serve",
				name,
			],
		)
		socketPath = shlex.quote(f"{KEYD_DIRECTORY}/{name}.sock")
		ground.waitFor(lambda: ground.machine.execute(f"test -S {socketPath}")[0] == 0, f"the client {name}")

	def cgroup(self) -> str:
		return self.ground.shell(f"cat /proc/{self.pid}/cgroup").strip()


def refused(ground: "Ground", name: str, how: str) -> dict:
	"""A new client, run as how, is turned away; answers the GOODBYE."""
	client = ground.keydClient(name, how)
	answer = client.connect()
	assert answer["welcome"] is None and answer["goodbye"], answer
	ground.machine.log(f"{name}, run as {how}: {answer['goodbye']['reason']}, {answer['goodbye']['text']!r}")
	return answer["goodbye"]


def nothingHeld(ground: "Ground", keyboard: "FakeKeyboard", since: "Mark") -> None:
	"""Nothing has been grabbed since since: a key typed now reaches the readers of the keyboard itself,
	and the helper has not said it captures."""
	mark = ground.mark()
	keyboard.tap("KEY_A")
	ground.waitForKeys("evdev", [("KEY_A", 1), ("KEY_A", 0)], mark, device=UHID)
	said = [line for _t, line in ground.helperLog(since) if "capturing" in line]
	assert not said, said


def facts(ground: "Ground", pid: int) -> tuple[str, str, str]:
	"""The comm, first word of the command line and unit of process pid, as the guest has them."""
	comm = ground.shell(f"cat /proc/{pid}/comm").strip()
	program = ground.shell(f"tr '\\0' '\\n' < /proc/{pid}/cmdline | head -n 1").strip().split()[0]
	cgroup = ground.shell(f"cat /proc/{pid}/cgroup").strip()
	unified = [line for line in cgroup.splitlines() if line.startswith("0::")]
	unit = (unified or cgroup.splitlines())[0].rsplit("/", 1)[1]
	return comm, program, unit


def raceIn(ground: "Ground", cgroup: str, how: str) -> dict:
	result = json.loads(ground.shell(f"{RACE} {USER} {cgroup} {how}"))
	ground.machine.log(f"the race, the caller {how}: {result}")
	return result


def polkitLog(ground: "Ground", since: float) -> list[str]:
	text = ground.shell(f"journalctl -o json --no-pager -t {POLKIT_TAG} 2>/dev/null || true")
	lines = []
	for line in text.splitlines():
		if not line.strip():
			continue
		entry = json.loads(line)
		message = entry.get("MESSAGE")
		if isinstance(message, list):
			message = bytes(message).decode(errors="replace")
		if int(entry["__MONOTONIC_TIMESTAMP"]) / 1e6 >= since and "ground: process" in str(message):
			lines.append(str(message))
	return lines


def allowedGroup(ground: "Ground", keyboard: "FakeKeyboard") -> None:
	rules = ground.shell("cat /etc/polkit-1/rules.d/*.rules")
	assert GROUP_RULE in rules, rules

	with ground.subtest("a user outside the group is turned away"):
		assert "linda" not in ground.shell(f"id -nG {USER}").split()
		mark = ground.mark()
		for name, how in (("notMemberX", "session"), ("notMemberManager", "userManager")):
			goodbye = refused(ground, name, how)
			assert goodbye["reason"] == "NOT_AUTHORIZED" and "polkit" in goodbye["text"], goodbye
		nothingHeld(ground, keyboard, mark)

	with ground.subtest("a member of the group is welcomed"):
		ground.shell(f"gpasswd -a {USER} linda")
		assert "linda" in ground.shell(f"id -nG {USER}").split()
		for name, how in (("memberX", "session"), ("memberManager", "userManager")):
			client = ground.keydClient(name, how)
			mark = ground.mark()
			client.capture(UHID, since=mark)
			keyboard.tap("KEY_B")
			key = client.waitFor("KEY", mark)
			assert (key["key"], key["value"]) == ("KEY_B", 1), key
			client.call("close")

	with ground.subtest("a process of another user, or of root, is still turned away"):
		mark = ground.mark()
		assert refused(ground, "bob", "bob")["reason"] == "NOT_IN_FRONT"
		assert refused(ground, "root", "root")["reason"] == "NOT_IN_FRONT"
		nothingHeld(ground, keyboard, mark)


def admission(ground: "Ground", xSession: str) -> None:
	with ground.subtest("a process of the session in front is welcomed"):
		mark = ground.mark()
		client = ground.keydClient("inX")
		answer = client.connect()
		assert answer["welcome"], answer
		said = ground.waitForHelperLog("admitted process", mark)[1]
		ground.machine.log(f"the helper: {said}; the X session is {xSession}")
		assert said.endswith(f"of session {xSession}"), said
		ground.machine.log(
			f"admitted {answer['welcome']['t'] - mark.t:.3f} s after the mark, logind and polkit asked"
		)
		client.call("close")

	with ground.subtest(
		"a process of the user outside any session is welcomed as of the user's graphical session"
	):
		mark = ground.mark()
		client = ground.keydClient("outside", "userManager")
		pid = client.pid
		cgroup = ground.shell(f"cat /proc/{pid}/cgroup").strip()
		ground.machine.log(f"the client's control group: {cgroup}")
		assert "session-" not in cgroup, cgroup
		answer = client.connect()
		said = [line for _t, line in ground.helperLog(mark)]
		ground.machine.log(f"the helper: {said}")
		assert answer["welcome"], answer
		assert said[-1].endswith(f"of session {xSession}"), said
		client.call("close")

	with ground.subtest("a caller that says nothing, or speaks another version, is turned away"):
		mark = ground.mark()
		client = ground.keydClient("mute")
		answer = client.connect(hello=False)
		assert answer["goodbye"] and answer["goodbye"]["reason"] == "SILENT", answer
		ground.machine.log(f"a mute caller was turned away after {answer['goodbye']['t'] - mark.t:.3f} s")
		answer = client.connect(version=2)
		assert answer["goodbye"]["reason"] == "VERSION" and answer["goodbye"]["version"] == 1, answer

	with ground.subtest("a welcomed client that sends rubbish is dropped"):
		client = ground.keydClient("rubbish")
		assert client.connect()["welcome"]
		mark = ground.mark()
		client.call("send", hex=struct.pack("<BQB", 0x04, 1, 7).hex())
		goodbye = client.waitFor("GOODBYE", mark)
		assert goodbye["reason"] == "MALFORMED", goodbye
		ground.machine.log(f"rubbish: {goodbye['text']!r}")


def journal(ground: "Ground", keyboard: "FakeKeyboard") -> None:
	for name, how in (("namedX", "session"), ("namedManager", "userManager")):
		with ground.subtest(f"the admitted client is named by its comm and unit ({how})"):
			client = ground.keydClient(name, how)
			pid = client.pid
			comm, program, unit = facts(ground, pid)
			ground.machine.log(f"{name}: comm {comm!r}, program {program!r}, unit {unit!r}")
			if how == "session":
				assert unit.startswith("session-") and unit.endswith(".scope"), unit
			else:
				assert unit == f"{client.unit}.service", unit
			mark = ground.mark()
			assert client.connect()["welcome"]
			admitted = ground.waitForHelperLog(f"admitted process {pid} ", mark)
			said = [(t, line) for t, line in ground.helperLog(mark) if f": process {pid} is " in line]
			assert len(said) == 1, said
			ground.machine.log(f"the helper: {said[0][1]!r}, then {admitted[1]!r}")
			found = CLIENT_LINE.match(said[0][1])
			assert found, said
			assert found["comm"] == comm and found["program"] == program and found["unit"] == unit, (
				found.groupdict(),
				(comm, program, unit),
			)
			assert said[0][0] <= admitted[0], (said, admitted)
			client.call("close")

	with ground.subtest("nothing of the keys a client hears reaches the journal"):
		mark = ground.mark()
		client = ground.keydClient("typing")
		client.verdicts("pass", KEY_Q="keep", KEY_J="keep")
		client.capture(UHID, since=mark)
		typed = ["KEY_Q", "KEY_W", "KEY_J", "KEY_Z", "KEY_LEFTSHIFT", "KEY_X"]
		keyboard.tap(*typed)
		ground.waitFor(
			lambda: sum(1 for k in client.keys(mark) if k["value"] == 1) >= len(typed),
			"the client to hear every key",
		)
		client.stop()
		ground.waitForHelperLog("let go", mark)
		said = [line for _t, line in ground.helperLog(mark)]
		ground.machine.log(f"the helper said {len(said)} lines meanwhile")
		for line in said:
			assert "KEY_" not in line, line
			for word in ("key code", "keycode", "pressed", "released"):
				assert word not in line.lower(), line
		client.call("close")


def sandboxed(ground: "Ground", keyboard: "FakeKeyboard") -> None:
	for name, unit in (
		("flatpak", "app-flatpak-test-1"),
		("snap", "snap.test.test-1"),
	):
		with ground.subtest(f"a caller in a scope named as {name} names its own is turned away"):
			client = ScopedClient(ground, name, f"--unit={unit}")
			cgroup = client.cgroup()
			ground.machine.log(f"{name}'s control group: {cgroup}")
			assert cgroup.endswith(f"/{unit}.scope"), cgroup
			mark = ground.mark()
			answer = client.connect()
			assert answer["welcome"] is None and answer["goodbye"], answer
			goodbye = answer["goodbye"]
			ground.machine.log(f"{name}: {goodbye['reason']}, {goodbye['text']!r}")
			assert goodbye["reason"] == "NOT_AUTHORIZED", goodbye
			assert f"{unit}.scope" in goodbye["text"] and "sandboxed" in goodbye["text"], goodbye
			said = [line for _t, line in ground.helperLog(mark)]
			assert any(f"turned away process {client.pid} " in line for line in said), said
			nothingHeld(ground, keyboard, mark)

	for name, options in (
		("inName", ["--unit=ground-app-flatpak-test-2"]),
		("inSlice", ["--unit=ground-sliced-3", "--slice=app-flatpak-test"]),
	):
		with ground.subtest(f"a caller with the words elsewhere in its path is welcomed ({name})"):
			client = ScopedClient(ground, name, *options)
			cgroup = client.cgroup()
			ground.machine.log(f"{name}'s control group: {cgroup}")
			assert "app-flatpak-" in cgroup, cgroup
			assert not cgroup.rsplit("/", 1)[1].startswith("app-flatpak-"), cgroup
			answer = client.connect()
			assert answer["welcome"], answer
			client.capture(UHID)
			mark = ground.mark()
			keyboard.tap("KEY_A")
			key = client.waitFor("KEY", mark)
			assert (key["key"], key["value"]) == ("KEY_A", 1), key
			client.call("close")


def pidfd(ground: "Ground", xSession: str) -> None:
	unit = f"session-{xSession}.scope"
	cgroup = ground.shell(f"systemctl show {unit} -P ControlGroup").strip()
	assert cgroup.endswith(f"/{unit}"), cgroup

	with ground.subtest("a caller that ended, whose number a process of the session took, is turned away"):
		mark = ground.mark()
		result = raceIn(ground, cgroup, "ends")
		caller = result["connector"]
		assert result["impostor"] == caller, result
		assert result["impostorCgroup"].endswith(f"/{unit}"), result
		answer = result["answer"]
		assert answer and answer["type"] == "GOODBYE", result
		assert answer["reason"] == "NOT_IN_FRONT" and answer["text"] == f"process {caller} has ended", answer
		ground.waitForHelperLog(f"turned away process {caller} ", mark)
		said = [line for _t, line in ground.helperLog(mark)]
		assert not any("admitted process" in line or f"process {caller} is" in line for line in said), said
		asked = polkitLog(ground, mark.t)
		assert not asked, f"polkit was asked about the process that took the number: {asked}"

	with ground.subtest("the same caller still there is welcomed, and polkit is given its pidfd"):
		mark = ground.mark()
		result = raceIn(ground, cgroup, "stays")
		caller = result["connector"]
		assert result["answer"] == {"type": "WELCOME"}, result
		said = ground.waitForHelperLog(f"admitted process {caller} ", mark)[1]
		assert said.endswith(f"of session {xSession}"), said
		asked = ground.waitFor(lambda: polkitLog(ground, mark.t), "polkit's rule to log the question")
		ground.machine.log(f"polkit: {asked}")
		assert asked == [f"ground: process {caller} is in unit {unit}"], asked


def notInFront(ground: "Ground", keyboard: "FakeKeyboard", xSession: str) -> None:
	desktop = int(ground.shell("fgconsole").strip())
	console = 3 if desktop != 3 else 4
	ground.machine.log(f"the X session, {xSession}, is on console {desktop}; the text console is {console}")

	with ground.subtest("a process of a session of the same user that is not in front is turned away"):
		mark = ground.mark()
		ground.shell(f"chvt {console}")

		def textSession() -> str:
			active = ground.shell("loginctl show-seat seat0 -P ActiveSession").strip()
			if active in ("", xSession):
				return ""
			return active if ground.shell(f"loginctl show-session {active} -P User").strip() == "1000" else ""

		session = ground.waitFor(textSession, "alice's text console session to be in front", 30)
		ground.waitForHelperLog(f'Session {{ id: "{session}", uid: 1000, ', mark)
		ground.machine.log(ground.shell("loginctl list-sessions --no-legend"))
		goodbye = refused(ground, "behindX", "session")
		assert goodbye["reason"] == "NOT_IN_FRONT" and "is not in front" in goodbye["text"], goodbye
		nothingHeld(ground, keyboard, mark)

	with ground.subtest("a process of the user's systemd manager is welcomed as of her session in front"):
		mark = ground.mark()
		client = ground.keydClient("behindManager", "userManager")
		assert client.connect()["welcome"]
		said = ground.waitForHelperLog("admitted process", mark)[1]
		assert said.endswith(f"of session {session}"), said
		client.call("close")

	with ground.subtest("back in front, the session's process is welcomed"):
		mark = ground.mark()
		ground.shell(f"chvt {desktop}")
		ground.waitForHelperLog(f'Session {{ id: "{xSession}", uid: 1000, ', mark)
		client = ground.keydClient("again")
		assert client.connect()["welcome"]


def run(ground: "Ground") -> None:
	ground.openWindow()
	ground.waitForHelper()
	keyboard = ground.uhidKeyboard(UHID)
	xSession = ground.shell("loginctl show-seat seat0 -P ActiveSession").strip()
	allowedGroup(ground, keyboard)
	admission(ground, xSession)
	journal(ground, keyboard)
	sandboxed(ground, keyboard)
	pidfd(ground, xSession)
	notInFront(ground, keyboard, xSession)

	with ground.subtest("every caller was held by a pidfd"):
		said = [line for _t, line in ground.helperLog()]
		assert not any("judged by their start time alone" in line for line in said), said

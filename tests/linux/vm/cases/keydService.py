"""The service as the flake's NixOS module installs it: the unit's settings as systemd has them, what
systemd-analyze security makes of its sandbox, the process's user, groups and capabilities, the
socket's directory and mode, /dev/uinput's ACL, the polkit action, and the helper's refusal to run as
root. The analysis goes to the log.
"""

import re
import struct
from typing import TYPE_CHECKING

if TYPE_CHECKING:
	from ground import Ground

UNIT = "linda-keyd.service"
ACTION = "io.github.mudb0y.linda.keyd.capture"


def run(ground: "Ground") -> None:
	pid = ground.waitForHelper()

	with ground.subtest("the unit as systemd has it"):
		properties = dict(
			line.split("=", 1)
			for line in ground.shell(
				f"systemctl show {UNIT} -p Type -p User -p Group -p SupplementaryGroups -p Restart -p WatchdogUSec "
				"-p TimeoutAbortUSec -p WatchdogSignal -p OOMScoreAdjust -p LimitCORE -p NoNewPrivileges -p CapabilityBoundingSet "
				"-p RuntimeDirectory -p UnitFileState -p NotifyAccess -p StartLimitBurst -p StartLimitIntervalUSec"
			).splitlines()
		)
		ground.machine.log(f"{properties}")
		expected = {
			"Type": "notify",
			"User": "linda-keyd",
			"Group": "linda-keyd",
			"SupplementaryGroups": "input",
			"Restart": "always",
			"WatchdogUSec": "2s",
			"TimeoutAbortUSec": "1s",
			"WatchdogSignal": "9",
			"OOMScoreAdjust": "-900",
			"LimitCORE": "0",
			"NoNewPrivileges": "yes",
			"CapabilityBoundingSet": "",
			"RuntimeDirectory": "linda-keyd",
			"UnitFileState": "enabled",
			"NotifyAccess": "main",
			"StartLimitBurst": "3",
			"StartLimitIntervalUSec": "2min",
		}
		assert {k: properties.get(k) for k in expected} == expected, properties

	with ground.subtest("what systemd-analyze security says of its sandbox"):
		report = ground.machine.execute(f"systemd-analyze security --no-pager {UNIT}")[1]
		ground.machine.log(report)
		exposure = float(re.search(r"Overall exposure level for \S+: ([0-9.]+)", report)[1])
		assert exposure <= 1.0, exposure

	with ground.subtest("the process: its user, groups and capabilities, and what it may reach"):
		status = dict(line.split(":", 1) for line in ground.shell(f"cat /proc/{pid}/status").splitlines())
		uid = ground.shell("id -u linda-keyd").strip()
		inputGid = ground.shell("getent group input | cut -d: -f3").strip()
		ground.machine.log(
			f"Uid {status['Uid'].split()}, Groups {status['Groups'].split()}, CapEff {status['CapEff'].strip()}"
		)
		assert status["Uid"].split() == [uid] * 4, status["Uid"]
		primaryGid = ground.shell("id -g linda-keyd").strip()
		assert sorted(status["Groups"].split()) == sorted([inputGid, primaryGid]), status["Groups"]
		assert int(status["CapEff"], 16) == 0 and int(status["CapPrm"], 16) == 0, status["CapEff"]
		# Not dumpable, so its /proc entries are root's.
		assert ground.shell(f"stat -c %U /proc/{pid}/environ").strip() == "root"
		# Two independent opens of /dev/uinput from systemd, no access of its own.
		# Standard input and output are /dev/null after taking the keyboard descriptor.
		held = ground.shell(f"ls -l /proc/{pid}/fd | grep -c ' -> /dev/uinput$' || true").strip()
		assert held == "2", ground.shell(f"ls -l /proc/{pid}/fd")
		assert ground.shell(f"readlink /proc/{pid}/fd/0 /proc/{pid}/fd/1").split() == ["/dev/null"] * 2
		assert "linda-keyd" not in ground.shell("getfacl -cp /dev/uinput")
		socket = ground.shell("stat -c '%A %U' /run/linda-keyd/socket /run/linda-keyd").splitlines()
		ground.machine.log(f"the socket and its directory: {socket}")
		assert socket == ["srw-rw-rw- linda-keyd", "drwxr-xr-x linda-keyd"], socket
		policy = ground.shell(f"pkaction --action-id {ACTION} --verbose")
		assert "keyboard and pointer input" in policy, policy
		assert " ".join(line for line in policy.splitlines() if "implicit" in line).split() == [
			"implicit",
			"any:",
			"no",
			"implicit",
			"inactive:",
			"no",
			"implicit",
			"active:",
			"yes",
		]
		# The sandbox lets it follow the console in front, which it says when it cannot.
		threads = ground.shell(f"cat /proc/{pid}/task/*/comm").split()
		ground.machine.log(f"its threads: {threads}")
		assert "console" in threads, threads
		assert not [line for _t, line in ground.helperLog() if "the console in front" in line]

	with ground.subtest("the helper refuses to run as root"):
		program = ground.shell(
			f"systemctl show -P ExecStart {UNIT} | grep -o 'path=[^ ;]*' | cut -d= -f2"
		).strip()
		status, output = ground.machine.execute(f"{program} 2>&1")
		ground.machine.log(f"{program} as root: status {status}, {output.strip()!r}")
		assert status == 1 and "never as root" in output, output
		assert pid == ground.helperPid()

	with ground.subtest("keyboard-only capture creates neither a mouse nor a joystick"):
		ground.shell("modprobe joydev")
		keyboard = "Ground pointer test keyboard"
		ground.uhidKeyboard(keyboard)
		client = ground.keydClient("keyboard-only")
		client.capture(keyboard)
		ground.shell("udevadm settle")
		assert lindaDevices(ground) == ["Linda virtual keyboard"]
		client.call("close")
		ground.waitForHelperLog("has gone")

	with ground.subtest("a separate absolute pointer releases a held button on disconnect"):
		client = ground.keydClient("pointer")
		assert client.connect(features=32)["welcome"]["features"] == 32
		client.capture(keyboard)
		ground.shell("udevadm settle")
		assert lindaDevices(ground) == ["Linda virtual keyboard", "Linda virtual pointer"]
		# The keyboard is already settled, the pointer has just been created.
		ground.settle(1.2)
		client.call("send", hex=struct.pack("<BIHH", 9, 1, 16384, 49152).hex())
		assert client.waitFor("POINTED")["outcome"] == 1

		def positioned() -> bool:
			position = client.call("pointer")
			return abs(position["x"] - 0.25) < 0.02 and abs(position["y"] - 0.75) < 0.02

		ground.waitFor(positioned, "the mouse to move on the guest display")
		client.call("send", hex=struct.pack("<BIBB", 10, 2, 1, 1).hex())
		assert client.waitFor("POINTED", where=lambda r: r["tag"] == 2)["outcome"] == 1
		ground.waitFor(lambda: client.call("pointer")["down"], "the button to go down")
		client.call("close")
		ground.waitFor(lambda: not client.call("pointer")["down"], "the button to come back up")
		ground.waitFor(lambda: lindaDevices(ground) == ["Linda virtual keyboard"], "pointer removal")
		assert pid == ground.helperPid()

	with ground.subtest("an older unit still supplies the keyboard without granting pointer support"):
		# Simulate a service manager without OpenFile= using a guest-only, volatile drop-in.
		ground.shell(
			f"mkdir -p /run/systemd/system/{UNIT}.d && "
			f"printf '[Service]\\nOpenFile=\\n' > /run/systemd/system/{UNIT}.d/without-pointer.conf && "
			f"systemctl daemon-reload && systemctl restart {UNIT}"
		)
		ground.waitForHelper()
		client = ground.keydClient("older-unit")
		assert client.connect(features=1 | 32)["welcome"]["features"] == 1
		client.capture(keyboard)
		assert lindaDevices(ground) == ["Linda virtual keyboard"]
		client.call("close")


def lindaDevices(ground: "Ground") -> list[str]:
	"""Check actual joydev attachments, not only the classifications from udev."""
	names = ground.shell(
		"for d in /sys/devices/virtual/input/input*; do "
		'case "$(cat "$d/name")" in "Linda virtual "*) '
		'for child in "$d"/js*; do [ ! -e "$child" ] || exit 1; done; '
		'cat "$d/name";; esac; done'
	)
	return sorted(names.splitlines())

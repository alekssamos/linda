"""Remote Access typed keys when the route changes under a held key: a release goes to the source
that accepted its press, not to whichever source holds the keyboard now."""

from kernelChild import runKernelChild
from keydStandIn import FEATURE_LATE_PASS, FEATURE_TYPING, FEATURE_WAIT

CHILD = r"""
source = startSource("x11")
source.typeKey(0xA2, False, False)
time.sleep(0.25)
initial = windowKeys()
assert any(down for _, down in initial)
source.setRoute("auto")
deadline = time.monotonic() + 6
while not (source.isKernel and keyboard.capturing) and time.monotonic() < deadline:
	time.sleep(0.05)
assert source.isKernel and keyboard.capturing
source.typeKey(0xA2, False, True)
time.sleep(0.35)
events = windowKeys()
result = {"released": any(not down for _, down in events), "pending": bool(source._x._typedDown)}
source.releaseTypedKeys()
time.sleep(0.2)
source.stop()
keyboard.close()
"""


def test_remoteReleaseFollowsThePressWhenKeydTakesOver(tmp_path):
	value = runKernelChild(
		tmp_path,
		CHILD,
		standIn={"features": FEATURE_WAIT | FEATURE_TYPING | FEATURE_LATE_PASS},
	)
	assert value == {"released": True, "pending": False}


HELD_MODIFIER_CHILD = r"""
source = startSource("auto")
assert source.isKernel and keyboard.capturing
source.typeKey(0xA2, False, False)
time.sleep(0.25)
held = windowKeys()
keyboard.vanish()
deadline = time.monotonic() + 6
while source.isKernel and time.monotonic() < deadline:
	time.sleep(0.05)
fallenBack = not source.isKernel
time.sleep(0.35)
letGo = windowKeys()
source.typeKey(0xA2, False, True)
time.sleep(0.35)
afterRelease = windowKeys()
result = {
	"held": held,
	"fellBack": fallenBack,
	"letGo": letGo,
	"afterRelease": afterRelease,
	"pending": bool(source._x._typedDown),
	"nvda": [[e["vk"], e["up"]] for e in delivered if e["vk"] == 0xA2],
}
source.releaseTypedKeys()
time.sleep(0.2)
source.stop()
keyboard.close()
"""


def test_remoteReleaseAfterTheHelperVanishesWhileModifierIsHeld(tmp_path):
	value = runKernelChild(
		tmp_path,
		HELD_MODIFIER_CHILD,
		standIn={"features": FEATURE_WAIT | FEATURE_TYPING | FEATURE_LATE_PASS},
	)
	assert value["held"] == [[29, True]], value
	assert value["fellBack"], value
	assert value["letGo"] == [[29, False]], value
	assert value["afterRelease"] == [], value
	assert value["pending"] is False, value
	assert value["nvda"] == [[0xA2, False], [0xA2, True]], value

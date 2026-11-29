"""Match rules and the libatspi that will not take them: a rule's None criteria, and the walk taken
when they are refused.

libatspi before 2.53.1 carries no nullability for atspi_match_rule_new's arrays, so PyGObject raises
for the None the client passes for every criterion a rule does not use. Every Collection query that
found the focus, or a status bar, failed there: in the core pump's focus flush a TypeError came back
for each focus event. The client now remembers the refusal and finds what it asked for by walking the
tree, as it does for a toolkit without Collection.

nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_atspiMatchRule.py
"""

import harness

#: A window whose focus sits under a panel, with a button and a check box that both have it, as Qt
#: leaves the current item of a list focused.
TREE = """
from linuxPlatform.atspi import client

BUS = ":1.42"
root = client.Node(BUS, "/root", None)
panel = client.Node(BUS, "/root/panel", None)
button = client.Node(BUS, "/root/panel/button", None)
checkBox = client.Node(BUS, "/root/panel/checkBox", None)
children = {root.key: [panel], panel.key: [button, checkBox]}
states = {
	root.key: frozenset({"showing"}),
	panel.key: frozenset({"showing"}),
	button.key: frozenset({"focused", "showing"}),
	checkBox.key: frozenset({"focused", "showing"}),
}
roles = {button.key: "push button", checkBox.key: "check box"}


class Tree(client.Client):
	def __init__(self):
		pass

	def interfaces(self, node):
		return frozenset({"Accessible", "Collection"})

	def children(self, node, limit=None):
		return list(children.get(node.key, []))

	def childCount(self, node):
		return len(children.get(node.key, []))

	def childAt(self, node, index):
		return children[node.key][index]

	def states(self, node):
		return states[node.key]

	def role(self, node):
		return roles.get(node.key, "panel")
"""


def test_walk_when_the_rule_is_refused(tmp_path):
	"""With the rule refused, state and role matches are found by walking the tree instead."""
	done = harness.runChild(
		tmp_path,
		TREE
		+ """
client._matchRuleRefusesNulls = True
tree = Tree()
result = {
	"both": tree.matchesWithState(root, "focused", 8) == [button, checkBox],
	"first": tree.firstMatchWithState(root, "focused") == button,
	"role": tree.firstMatchWithRole(root, "push button") == button,
}
""",
	)
	done.assertClean()
	assert done.value == {"both": True, "first": True, "role": True}


def test_refusal_is_remembered(tmp_path):
	"""The first rule a libatspi refuses is the last one tried, and only a None is refused."""
	done = harness.runChild(
		tmp_path,
		"""
from types import SimpleNamespace

from linuxPlatform.atspi import client

calls = []


class Refusing:
	@staticmethod
	def new(*args):
		calls.append(args)
		raise TypeError("Argument 2 does not allow None as a value")


real = client.Atspi
client.Atspi = SimpleNamespace(MatchRule=Refusing, CollectionMatchType=real.CollectionMatchType)
try:
	first = client._matchRule(None, real.CollectionMatchType.NONE)
	second = client._matchRule(None, real.CollectionMatchType.NONE)
finally:
	client.Atspi = real
result = {
	"refused": first is None and second is None,
	"tried": len(calls),
	"refusesNulls": client._matchRuleRefusesNulls,
}
""",
	)
	done.assertClean()
	assert done.value == {"refused": True, "tried": 1, "refusesNulls": True}


def test_rule_with_no_criteria(tmp_path):
	"""A libatspi that allows the Nones builds the rule, and nothing is walked."""
	done = harness.runChild(
		tmp_path,
		"""
from linuxPlatform.atspi import client

rule = client._matchRule(None, client.Atspi.CollectionMatchType.NONE)
result = {"rule": rule is not None, "refusesNulls": client._matchRuleRefusesNulls}
""",
	)
	done.assertClean()
	assert done.value == {"rule": True, "refusesNulls": False}

# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2012-2026 NV Access Limited, Joseph Lee, Babbage B.V., Kefas Lungu, Linda contributors
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Linux-backed compatibility subset of NVDA's touchHandler module.

Linda takes no input from touch screens. Add-ons that never use touch still import this module to ask
whether there is any, as ObjPad does to decide which settings to show.
"""

#: NVDA's touch input while it runs, which is never here.
handler = None


def touchSupported(debugLog: bool = False) -> bool:
	"""Whether NVDA can take touch input: never on Linux.

	:param debugLog: Accepted as in NVDA, where it logs why there is no touch.
	"""
	return False

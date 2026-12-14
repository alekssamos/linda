"""What the cases of the Wayland guests share, beyond ground.py: default.nix makes this directory the
package wl for every case whose name begins wl, so that a case says from wl import lockScreen. The
X cases are not given it, so a change here runs none of them again.
"""

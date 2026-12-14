# The helper, and the kernel's SysRq handler on, so that a typed key it would take as a command is seen
# to be refused and the user's own is seen to reach it.
{
  imports = [ ../keyd.nix ];
  boot.kernel.sysctl."kernel.sysrq" = 1;
}

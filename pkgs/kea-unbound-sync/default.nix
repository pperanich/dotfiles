# Publish Kea DHCP leases as Unbound local data.
{
  lib,
  writeShellApplication,
  coreutils,
}:
writeShellApplication {
  name = "kea-unbound-sync";
  # unbound-control comes from the caller's PATH, so it matches the running Unbound.
  runtimeInputs = [ coreutils ];
  text = builtins.readFile ./kea-unbound-sync.sh;
  meta = with lib; {
    description = "Sync Kea DHCPv4 lease host names into Unbound local data";
    license = licenses.mit;
    platforms = platforms.unix;
  };
}

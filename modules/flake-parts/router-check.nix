# Hermetic tests for the router scripts that keep DNS names and the CrowdSec key current.
{ config, lib, ... }:
let
  bouncerDir = "/var/lib/crowdsec-caddy-bouncer";
  registerUnit =
    config.flake.nixosConfigurations.pp-router1.config.systemd.services.crowdsec-caddy-bouncer-register;
  rootStep = registerUnit.serviceConfig.ExecStartPost or "";
in
{
  perSystem =
    { pkgs, ... }:
    {
      checks = {
        kea-unbound-sync-test =
          let
            # Holds its records in ./zone, one "name IN A address" per line.
            unboundControl = pkgs.writeShellScriptBin "unbound-control" ''
              case "$1" in
                status) [ ! -e unbound-down ] ;;
                local_data) shift; grep -qxF "$*" zone || echo "$*" >> zone ;;
                local_data_remove) grep -v "^$2 " zone > zone.new; mv zone.new zone ;;
              esac
            '';
          in
          pkgs.runCommand "kea-unbound-sync-test"
            {
              nativeBuildInputs = [
                pkgs.kea-unbound-sync
                unboundControl
              ];
            }
            ''
              set -euo pipefail
              fail() { echo "FAIL: $*" >&2; exit 1; }
              cd "$(mktemp -d)"

              export LEASE_FILE="$PWD/leases.csv" TRACKING_FILE="$PWD/records" DOMAIN=home.arpa
              export PROTECTED_HOSTS="router nas" STATIC_HOSTS="nas=10.0.0.105"
              export SUBNET_ZONES="10.0.0=home.arpa 10.0.20=iot.home.arpa"

              # Rows as Kea 3.2 writes them: a release is state 3 with a lifetime of 0.
              header=address,hwaddr,client_id,valid_lifetime,expire,subnet_id,fqdn_fwd,fqdn_rev,hostname,state,user_context,pool_id
              now=$(date +%s)
              lease() { echo "$1,$2,,86400,$((now + 86400)),1010,0,0,$3,0,,0"; }
              release() { echo "$1,$2,,0,$now,1010,0,0,$3,3,,0"; }
              expect() {
                kea-unbound-sync > log 2>&1 || fail "$1: exited $?: $(cat log)"
                printf '%s\n' "nas.home.arpa. IN A 10.0.0.105" "''${@:2}" | sort > want
                sort zone | diff want - || fail "$1"
              }

              echo "nas.home.arpa. IN A 10.0.0.105" > zone
              {
                echo "$header"
                lease 10.0.0.105 02:00:00:00:00:09 nas
                lease 10.0.0.110 02:00:00:00:00:01 laptop
                lease 10.0.20.100 02:00:00:00:00:02 Camera_1
                lease 10.0.0.111 02:00:00:00:00:03 router
                lease 10.0.99.5 02:00:00:00:00:04 stranger
              } > leases.csv.2
              echo "$header" > leases.csv
              camera="camera1.iot.home.arpa. IN A 10.0.20.100"
              expect "first sync" "laptop.home.arpa. IN A 10.0.0.110" "$camera"

              lease 10.0.0.110 02:00:00:00:00:01 workbook >> leases.csv
              expect "a renamed client keeps its old name" "workbook.home.arpa. IN A 10.0.0.110" "$camera"

              release 10.0.0.110 02:00:00:00:00:01 workbook >> leases.csv
              expect "a released address keeps its name" "$camera"

              lease 10.0.0.110 02:00:00:00:00:05 phone >> leases.csv
              expect "a reassigned address" "phone.home.arpa. IN A 10.0.0.110" "$camera"

              lease 10.0.0.112 02:00:00:00:00:05 phone >> leases.csv
              expect "a client with two leases" "phone.home.arpa. IN A 10.0.0.112" "$camera"
              release 10.0.0.110 02:00:00:00:00:05 phone >> leases.csv
              expect "a release of the address a client left" "phone.home.arpa. IN A 10.0.0.112" "$camera"

              # A tracking file older than the reservation still lists its name.
              lease 10.0.0.105 02:00:00:00:00:09 nas >> leases.csv
              release 10.0.0.105 02:00:00:00:00:09 nas >> leases.csv
              echo "nas.home.arpa.=10.0.0.105" >> records
              expect "a static reservation" "phone.home.arpa. IN A 10.0.0.112" "$camera"

              # Unbound restarted and lost its dynamic records, but the tracking file survived.
              echo "nas.home.arpa. IN A 10.0.0.105" > zone
              expect "a restarted Unbound" "phone.home.arpa. IN A 10.0.0.112" "$camera"

              touch unbound-down
              cp records before
              lease 10.0.0.113 02:00:00:00:00:06 tablet >> leases.csv
              kea-unbound-sync > /dev/null || fail "exited $? while Unbound was down"
              cmp before records || fail "recorded a lease that Unbound never got"

              touch "$out"
            '';

        crowdsec-caddy-key-test =
          let
            # Registered names are lines of ./bouncers; ./next-key is the key that add prints.
            cscli = pkgs.writeShellScriptBin "cscli" ''
              [ ! -e cscli-down ] || exit 1
              case "$2" in
                list) jq -Rn '[inputs | {name: .}]' bouncers ;;
                delete) : > bouncers ;;
                add) echo "''${@: -1}" >> bouncers; cat next-key ;;
              esac
            '';
          in
          # The root step is built for the router, so it is only checked here, not run.
          assert lib.assertMsg (
            lib.hasPrefix "+/" rootStep && lib.hasSuffix "-restart-caddy-on-new-key" rootStep
          ) "crowdsec-caddy-bouncer-register has no root step that restarts Caddy";
          pkgs.runCommand "crowdsec-caddy-key-test"
            {
              nativeBuildInputs = [
                pkgs.jq
                cscli
              ];
              script = lib.replaceStrings [ bouncerDir ] [ "state" ] registerUnit.script;
              passAsFile = [ "script" ];
            }
            ''
              set -euo pipefail
              fail() { echo "FAIL: $*" >&2; exit 1; }
              cd "$(mktemp -d)"
              mkdir state
              : > bouncers
              register() { bash -e "$scriptPath"; }
              saved() { [ "$(cat state/env)" = "CROWDSEC_API_KEY=$1" ]; }
              # The unit's root step restarts Caddy when it finds this file.
              asks_for_restart() { rm state/env.changed 2>/dev/null; }

              : > next-key
              if register; then fail "accepted an empty key"; fi
              [ ! -e state/env ] || fail "saved an empty key"
              if asks_for_restart; then fail "an empty key asks for a Caddy restart"; fi

              echo first > next-key
              register || fail "a first registration exited $?"
              saved first || fail "the first key was not saved: $(cat state/env)"
              asks_for_restart || fail "a new key does not ask for a Caddy restart"

              echo second > next-key
              register || fail "a registered bouncer exited $?"
              saved first || fail "a valid key was replaced"
              if asks_for_restart; then fail "an unchanged key asks for a Caddy restart"; fi

              touch cscli-down
              if register; then fail "hid a cscli failure"; fi
              rm cscli-down
              saved first || fail "a cscli failure lost the key"

              : > bouncers
              register || fail "a lost registration exited $?"
              saved second || fail "a lost registration kept the old key"
              asks_for_restart || fail "a changed key does not ask for a Caddy restart"

              chmod u+w state/env
              echo CROWDSEC_API_KEY= > state/env
              echo third > next-key
              register || fail "a saved empty key exited $?"
              saved third || fail "a saved empty key was kept"

              touch "$out"
            '';
      };
    };
}

{
  runCommand,
  jq,
  rex,
}:
runCommand "rex-config-hosts-check" { nativeBuildInputs = [ jq ]; } ''
  # A short HOME keeps the server's socket path under the Unix socket limit.
  export HOME="$TMPDIR/h" XDG_CONFIG_HOME="$TMPDIR/h/.config" XDG_RUNTIME_DIR="$TMPDIR/r"
  mkdir -p "$XDG_CONFIG_HOME/rex" "$XDG_RUNTIME_DIR"
  ln -s ${../.} "$XDG_CONFIG_HOME/rex/rex-project-picker"
  cp ${../../../home/.config/rex/init.lua} "$XDG_CONFIG_HOME/rex/init.lua"

  # Each label with its endpoints, as a fresh server loads them from init.lua.
  hosts() {
    ${rex}/bin/rex hosts --json \
      | jq -r '.hosts[].host | "\(.label) \(.endpoints | join(","))"' | sort
    ${rex}/bin/rex server stop >/dev/null
  }

  got=$(hosts)
  if [ -n "$got" ]; then
    printf 'init.lua declared hosts without hosts.lua:\n%s\n' "$got" >&2
    exit 1
  fi

  ln -s ${../../../home-profiles/pperanich/rex-hosts.lua} "$XDG_CONFIG_HOME/rex/hosts.lua"
  got=$(hosts)
  want='pp-ms1 ssh://pp-ms1.pp-ts
  pp-ms1-hermes http://pp-ms1.pp-ts:7298
  pp-nas1 http://pp-nas1.pp-ts:7297,ssh://pp-nas1.pp-ts
  pp-router1 http://pp-router1.pp-ts:7297,ssh://pp-router1.pp-ts
  pp-wd1 http://pp-wd1.pp-ts:7298
  pp-wsl1 http://pp-wsl1.pp-ts:7297,ssh://pp-wsl1.pp-ts
  pp-wsl1-hermes http://hermes@pp-wsl1.pp-ts:7297'
  if [ "$got" != "$want" ]; then
    printf 'hosts with the personal hosts.lua:\n%s\n' "$got" >&2
    exit 1
  fi
  touch "$out"
''

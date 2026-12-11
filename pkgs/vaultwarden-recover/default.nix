# Ephemeral Vaultwarden backup restorer and vault exporter.
{
  lib,
  stdenv,
  writeShellApplication,
  coreutils,
  curl,
  jq,
  rclone,
  restic,
  sops,
  age,
  age-plugin-yubikey,
  sqlite,
  vaultwarden,
  bitwarden-cli,
  # Web Vault is omitted on Darwin by default because it is uncached there and triggers a full npm build.
  webvault ? if stdenv.hostPlatform.isLinux then vaultwarden.webvault else null,
}:
(writeShellApplication {
  name = "vaultwarden-recover";
  runtimeInputs = [
    coreutils
    curl
    jq
    rclone
    restic
    sops
    age
    age-plugin-yubikey
    sqlite
    vaultwarden
    bitwarden-cli
  ];
  runtimeEnv = lib.optionalAttrs (webvault != null) {
    VAULTWARDEN_RECOVER_WEB_VAULT_DIR = "${webvault}/share/vaultwarden/vault";
  };
  text = builtins.readFile ./vaultwarden-recover.sh;
})
// {
  meta = with lib; {
    description = "Restore a Vaultwarden Restic backup into a local ephemeral instance and export the vault";
    license = licenses.mit;
    platforms = platforms.unix;
    mainProgram = "vaultwarden-recover";
  };
}

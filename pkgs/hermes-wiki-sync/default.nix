# Filtered read-only sparse-checkout sync of the Hermes wiki for coding workers.
{
  lib,
  writeShellApplication,
  coreutils,
  findutils,
  git,
}:
writeShellApplication {
  name = "hermes-wiki-sync";
  runtimeInputs = [
    coreutils
    findutils
    git
  ];
  text = builtins.readFile ./hermes-wiki-sync.sh;

  meta = with lib; {
    description = "Sync a shallow, filtered sparse-checkout of the Hermes wiki";
    license = licenses.mit;
    platforms = platforms.unix;
    mainProgram = "hermes-wiki-sync";
  };
}

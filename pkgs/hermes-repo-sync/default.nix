# Fast-forward checkouts to origin/main, so worktrees cut from them start on current code.
{
  lib,
  writeShellApplication,
  coreutils,
  dotfiles-sync,
  gawk,
  git,
}:
(writeShellApplication {
  name = "hermes-repo-sync";
  runtimeInputs = [
    coreutils
    dotfiles-sync
    gawk
    git
  ];
  text = builtins.readFile ./hermes-repo-sync.sh;
})
// {
  meta = with lib; {
    description = "Fast-forward clean checkouts to origin/main";
    license = licenses.mit;
    platforms = platforms.unix;
    mainProgram = "hermes-repo-sync";
  };
}

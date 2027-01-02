# Fail-closed cache and simulator pruner for the Darwin Gitea Actions runner.
{
  lib,
  python3,
  stdenvNoCC,
}:
stdenvNoCC.mkDerivation {
  pname = "gitea-runner-cache-prune";
  version = "0.1.0";

  src = ./.;
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    install -Dm755 gitea_runner_cache_prune.py "$out/bin/gitea-runner-cache-prune"
    substituteInPlace "$out/bin/gitea-runner-cache-prune" \
      --replace-fail "#!/usr/bin/env python3" "#!${python3}/bin/python3"
    runHook postInstall
  '';

  meta = with lib; {
    description = "Fail-closed actcache, DerivedData, and orphaned CI simulator pruner for Darwin gitea-runner";
    license = licenses.mit;
    platforms = platforms.unix;
    mainProgram = "gitea-runner-cache-prune";
  };
}

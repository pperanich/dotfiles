# Pre-filter scripts copied into Hermes profile script directories.
{
  lib,
  stdenv,
  python3,
}:
stdenv.mkDerivation {
  pname = "hermes-automation-scripts";
  version = "0.2.0";

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./gitea_ci_watch.py
      ./wiki_garden_check.py
      ./worker_disk_watch.py
      ./hermes_hygiene_watch.py
      ./gitea_weekly_digest.py
      ./upstream_releases_check.py
      ./morning_context.py
      ./gitea_pr_critic.py
      ./public_tls_watch.py
      ./test_scripts.py
    ];
  };

  buildInputs = [ python3 ];

  doCheck = true;
  checkPhase = ''
    runHook preCheck
    ${python3.interpreter} -m unittest discover -s . -v
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall
    install -Dm755 gitea_ci_watch.py $out/share/hermes-scripts/gitea-ci-watch.py
    install -Dm755 wiki_garden_check.py $out/share/hermes-scripts/wiki-garden-check.py
    install -Dm755 worker_disk_watch.py $out/share/hermes-scripts/worker-disk-watch.py
    install -Dm755 hermes_hygiene_watch.py $out/share/hermes-scripts/hermes-hygiene-watch.py
    install -Dm755 gitea_weekly_digest.py $out/share/hermes-scripts/gitea-weekly-digest.py
    install -Dm755 upstream_releases_check.py $out/share/hermes-scripts/upstream-releases-check.py
    install -Dm755 morning_context.py $out/share/hermes-scripts/morning-context.py
    install -Dm755 gitea_pr_critic.py $out/share/hermes-scripts/gitea-pr-critic.py
    install -Dm755 public_tls_watch.py $out/share/hermes-scripts/public-tls-watch.py
    runHook postInstall
  '';

  meta = with lib; {
    description = "Cron pre-filter scripts for Hermes automation routines";
    license = licenses.mit;
    platforms = platforms.unix;
  };
}

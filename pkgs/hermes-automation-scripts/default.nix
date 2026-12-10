# Pre-filter scripts copied into Hermes profile script directories.
{
  lib,
  stdenv,
  python3,
}:
stdenv.mkDerivation {
  pname = "hermes-automation-scripts";
  version = "0.1.0";

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./gitea_ci_watch.py
      ./wiki_garden_check.py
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
    runHook postInstall
  '';

  meta = with lib; {
    description = "Cron pre-filter scripts for Hermes automation routines";
    license = licenses.mit;
    platforms = platforms.unix;
  };
}

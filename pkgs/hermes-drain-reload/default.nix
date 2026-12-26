# Deferred drain-and-reload coordinator for Hermes gateway and Rex upgrades.
{
  lib,
  python3,
  stdenvNoCC,
}:
stdenvNoCC.mkDerivation {
  pname = "hermes-drain-reload";
  version = "0.1.0";

  src = ./.;
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    install -Dm755 hermes_drain_reload.py "$out/bin/hermes-drain-reload"
    substituteInPlace "$out/bin/hermes-drain-reload" \
      --replace-fail "#!/usr/bin/env python3" "#!${python3}/bin/python3"
    runHook postInstall
  '';

  meta = with lib; {
    description = "Graceful background drain-and-reload helper for Hermes gateway and Rex";
    license = licenses.mit;
    platforms = platforms.unix;
    mainProgram = "hermes-drain-reload";
  };
}

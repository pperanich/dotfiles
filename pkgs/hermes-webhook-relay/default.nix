# Signed HTTP and SMTP webhook bridges for Hermes Agent.
{
  lib,
  stdenv,
  python3,
}:
stdenv.mkDerivation {
  pname = "hermes-webhook-relay";
  version = "0.1.0";

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./hermes_webhook_relay.py
      ./test_relay.py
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
    install -Dm755 hermes_webhook_relay.py $out/bin/hermes-webhook-relay
    runHook postInstall
  '';

  meta = with lib; {
    description = "Signed Alertmanager HTTP and Stalwart SMTP webhook bridges for Hermes";
    license = licenses.mit;
    platforms = platforms.unix;
    mainProgram = "hermes-webhook-relay";
  };
}

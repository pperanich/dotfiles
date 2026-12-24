# Idempotent MCP server config reconciler across interactive coding harnesses.
{
  lib,
  stdenvNoCC,
  python3,
  python3Packages,
}:
stdenvNoCC.mkDerivation {
  pname = "hermes-mcp-sync";
  version = "0.1.0";
  src = ./.;

  buildInputs = [ python3 ];
  nativeCheckInputs = [ python3Packages.pytest ];
  doCheck = true;

  dontBuild = true;

  checkPhase = ''
    runHook preCheck
    export PYTHONDONTWRITEBYTECODE=1
    pytest -v -o cache_dir="$TMPDIR/pytest-cache" tests
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/bin"
    install -m 0755 hermes_mcp_sync.py "$out/bin/hermes-mcp-sync"
    runHook postInstall
  '';

  meta = with lib; {
    description = "Idempotently merge managed stdio MCP entries across agy, claude, codex, and pi";
    license = licenses.mit;
    platforms = platforms.unix;
    mainProgram = "hermes-mcp-sync";
  };
}

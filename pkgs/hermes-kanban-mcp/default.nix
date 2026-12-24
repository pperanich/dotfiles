# Pure-Python stdlib read-only MCP stdio server over Hermes Kanban SQLite boards.
{
  lib,
  stdenvNoCC,
  python3,
  python3Packages,
}:
stdenvNoCC.mkDerivation {
  pname = "hermes-kanban-mcp";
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
    install -m 0755 hermes_kanban_mcp.py "$out/bin/hermes-kanban-mcp"
    runHook postInstall
  '';

  meta = with lib; {
    description = "Read-only JSON-RPC 2.0 MCP stdio server for Hermes Kanban SQLite boards";
    license = licenses.mit;
    platforms = platforms.unix;
    mainProgram = "hermes-kanban-mcp";
  };
}

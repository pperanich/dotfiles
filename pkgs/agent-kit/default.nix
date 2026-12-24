# Pre-tool guards and commit hooks for AI coding agents (agy, Claude Code, Codex, pi).
{
  lib,
  python3Packages,
  git,
}:
let
  pyproject = lib.importTOML ../../agent-kit/pyproject.toml;
in
python3Packages.buildPythonApplication {
  pname = pyproject.project.name;
  inherit (pyproject.project) version;
  pyproject = true;

  src = lib.fileset.toSource {
    root = ../../agent-kit;
    fileset = lib.fileset.unions [
      ../../agent-kit/pyproject.toml
      ../../agent-kit/README.md
      ../../agent-kit/claude
      ../../agent-kit/git-hooks
      ../../agent-kit/pi
      ../../agent-kit/skills
      ../../agent-kit/src
      ../../agent-kit/tests
    ];
  };

  build-system = [ python3Packages.uv-build ];

  postInstall = ''
    mkdir -p "$out/share/agent-kit"
    cp -r claude git-hooks pi skills "$out/share/agent-kit/"
  '';

  nativeCheckInputs = [
    python3Packages.pytestCheckHook
    git
  ];

  preCheck = ''
    export AGENT_KIT_TEST_GUARD="$out/bin/agent-guard"
  '';

  # test_template.py invokes uvx/copier over the network; run offline tests in the sandbox.
  disabledTestPaths = [ "tests/test_template.py" ];

  meta = {
    description = "Pre-tool guards and commit hooks for AI coding agents";
    license = lib.licenses.mit;
    platforms = lib.platforms.unix;
    mainProgram = "agent-guard";
  };
}

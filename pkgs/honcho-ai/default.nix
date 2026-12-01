{
  lib,
  fetchurl,
  python314Packages,
  targetPythonPackages ? python314Packages,
}:
# Packaged without propagated runtime deps because Hermes's sealed uv2nix venv
# already supplies httpx, pydantic, and certifi and rejects duplicate dist-info.
targetPythonPackages.buildPythonPackage rec {
  pname = "honcho-ai";
  version = "2.10.0";
  format = "wheel";

  src = fetchurl {
    url = "https://files.pythonhosted.org/packages/2f/4c/b4e4e92e491efce0a7e220757f5462a4b8f30bdbf2c07278fd1c2914bca7/honcho_ai-${version}-py3-none-any.whl";
    hash = "sha256-hr7JfgkXMQxKFxI8MGjXbc9iZyE898xJoyNAAeF9xHY=";
  };

  dependencies = [ ];
  dontCheckRuntimeDeps = true;
  doCheck = false;

  meta = {
    description = "Python SDK for Honcho memory infrastructure (packaged for Hermes extraPythonPackages)";
    homepage = "https://github.com/plastic-labs/honcho";
    license = lib.licenses.mit;
  };
}

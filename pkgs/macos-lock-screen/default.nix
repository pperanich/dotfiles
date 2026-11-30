# Locks the macOS physical console when the invoking user owns /dev/console.
{
  lib,
  stdenv,
}:
stdenv.mkDerivation {
  pname = "macos-lock-screen";
  version = "0.1.0";

  src = lib.fileset.toSource {
    root = ./.;
    fileset = ./main.c;
  };

  buildPhase = ''
    runHook preBuild
    "$CC" -O2 -Wall -Wextra -Werror -o macos-lock-screen main.c
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    install -Dm755 macos-lock-screen "$out/bin/macos-lock-screen"
    runHook postInstall
  '';

  meta = with lib; {
    description = "Lock macOS console immediately when the calling user owns /dev/console";
    license = licenses.mit;
    platforms = platforms.darwin;
    mainProgram = "macos-lock-screen";
  };
}

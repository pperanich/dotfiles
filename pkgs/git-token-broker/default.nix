{
  lib,
  buildGoModule,
}:
buildGoModule {
  pname = "git-token-broker";
  version = "0.2.0";

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./go.mod
      ./cmd
      ./internal
    ];
  };

  vendorHash = null;

  # Omit subPackages so checkPhase runs every internal/* test while installing only cmd/* binaries.
  checkFlags = [ "-v" ];

  meta = with lib; {
    description = "Privilege-separated short-lived Git token broker with human approval";
    license = licenses.mit;
    platforms = platforms.unix;
    mainProgram = "git-broker";
  };
}

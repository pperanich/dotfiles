# Darwin Google Drive Restic backup runner and CDHash-stable TCC launcher bundle.
{
  lib,
  stdenv,
  writeShellApplication,
  restic,
  rclone,
  coreutils,
  curl,
  sqlite-snapshot,
}:
let
  # Minimal native Mach-O launcher with zero /nix/store references so nix upgrades
  # do not invalidate the macOS TCC Full Disk Access grant on ResticGDriveBackup.app.
  launcherApp = stdenv.mkDerivation {
    pname = "restic-gdrive-launcher-app";
    version = "1.0.0";

    src = lib.fileset.toSource {
      root = ./.;
      fileset = ./launcher.c;
    };

    buildPhase = ''
      runHook preBuild
      "$CC" -O2 -Wall -Wextra -Werror -o restic-gdrive-launcher launcher.c
      if grep -qa '/nix/store' restic-gdrive-launcher; then
        echo "ERROR: restic-gdrive-launcher unexpectedly embeds a /nix/store path" >&2
        exit 1
      fi
      runHook postBuild
    '';

    installPhase = ''
      runHook preInstall
      mkdir -p "$out/ResticGDriveBackup.app/Contents/MacOS"
      install -m 0755 restic-gdrive-launcher \
        "$out/ResticGDriveBackup.app/Contents/MacOS/restic-gdrive-launcher"
      cat > "$out/ResticGDriveBackup.app/Contents/Info.plist" <<'EOF'
      <?xml version="1.0" encoding="UTF-8"?>
      <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
      <plist version="1.0">
      <dict>
        <key>CFBundleExecutable</key>
        <string>restic-gdrive-launcher</string>
        <key>CFBundleIdentifier</key>
        <string>com.pperanich.restic-gdrive-backup</string>
        <key>CFBundleName</key>
        <string>ResticGDriveBackup</string>
        <key>CFBundlePackageType</key>
        <string>APPL</string>
        <key>CFBundleShortVersionString</key>
        <string>1.0</string>
        <key>CFBundleVersion</key>
        <string>1</string>
        <key>LSUIElement</key>
        <true/>
      </dict>
      </plist>
      EOF
      chmod 0644 "$out/ResticGDriveBackup.app/Contents/Info.plist"
      runHook postInstall
    '';

    meta = with lib; {
      description = "CDHash-stable native Mach-O TCC launcher for Darwin Restic backups";
      license = licenses.mit;
      platforms = platforms.darwin;
    };
  };

  runner = writeShellApplication {
    name = "restic-gdrive-backup";
    runtimeInputs = [
      restic
      rclone
      coreutils
      curl
      sqlite-snapshot
    ];
    text = builtins.readFile ./restic-gdrive-backup.sh;
  };
in
runner
// {
  inherit launcherApp;
  passthru = (runner.passthru or { }) // {
    inherit launcherApp;
  };
  meta = with lib; {
    description = "Darwin Google Drive Restic backup runner with SQLite snapshots and safe repo probing";
    license = licenses.mit;
    platforms = platforms.darwin;
    mainProgram = "restic-gdrive-backup";
  };
}

# Hermetic sandbox test for vaultwarden-recover restore, SQLite check, and SOPS decryption.
_: {
  perSystem =
    { pkgs, ... }:
    {
      checks.vaultwarden-recover-test =
        pkgs.runCommand "vaultwarden-recover-test"
          {
            nativeBuildInputs = [
              pkgs.vaultwarden-recover
              pkgs.restic
              pkgs.sqlite
              pkgs.age
              pkgs.sops
              pkgs.coreutils
              pkgs.vaultwarden
              pkgs.bitwarden-cli
            ];
          }
          ''
            set -euo pipefail

            work="$TMPDIR/work"
            export HOME="$work/home"
            export XDG_CACHE_HOME="$work/cache"
            export BITWARDENCLI_APPDATA_DIR="$work/bw"
            mkdir -p "$work/src/var/backups/sqlite" "$work/src/var/lib/vaultwarden/attachments" "$HOME" "$XDG_CACHE_HOME" "$BITWARDENCLI_APPDATA_DIR"

            vaultwarden-recover --help >/dev/null
            vaultwarden --version >/dev/null
            bw --version >/dev/null

            sqlite3 "$work/src/var/backups/sqlite/vaultwarden.sqlite3" <<'SQL'
            CREATE TABLE ciphers (id TEXT PRIMARY KEY, data TEXT NOT NULL);
            INSERT INTO ciphers (id, data) VALUES ('cipher-1', 'secret-cipher-blob');
            CREATE TABLE twofactor (uuid TEXT PRIMARY KEY, user_uuid TEXT NOT NULL, atype INTEGER NOT NULL);
            INSERT INTO twofactor (uuid, user_uuid, atype) VALUES ('tf-1', 'user-1', 7);
            INSERT INTO twofactor (uuid, user_uuid, atype) VALUES ('tf-2', 'user-1', 0);
            SQL

            printf 'attachment-payload\n' > "$work/src/var/lib/vaultwarden/attachments/test.txt"
            printf 'dummy-rsa-key\n' > "$work/src/var/lib/vaultwarden/rsa_key.pem"
            printf '{"domain":"https://prod.example.test"}\n' > "$work/src/var/lib/vaultwarden/config.json"

            printf 'test-restic-passphrase\n' > "$work/restic-pw"
            restic -r "$work/repo" --password-file "$work/restic-pw" init >/dev/null
            restic -r "$work/repo" --password-file "$work/restic-pw" backup \
              "$work/src/var/backups/sqlite/vaultwarden.sqlite3" \
              "$work/src/var/lib/vaultwarden" >/dev/null

            age-keygen -o "$work/keys.txt" 2>"$work/keygen.err"
            pubkey=$(age-keygen -y "$work/keys.txt")
            cat > "$work/.sops.yaml" <<EOF
            creation_rules:
              - path_regex: pp-test\.yaml$
                age: $pubkey
            EOF
            cat > "$work/pp-test.yaml" <<'EOF'
            rclone-gdrive-conf: |
              [gdrive]
              type = drive
            restic-gdrive-password: test-restic-passphrase
            EOF
            sops --config "$work/.sops.yaml" -e -i "$work/pp-test.yaml"
            export SOPS_AGE_KEY_FILE="$work/keys.txt"

            vaultwarden-recover stage \
              --sops-file "$work/pp-test.yaml" \
              --repo "$work/repo" \
              --sqlite-path "$work/src/var/backups/sqlite/vaultwarden.sqlite3" \
              --data-path "$work/src/var/lib/vaultwarden" \
              --strip-2fa \
              --out-dir "$work/out-strip"

            test "$(sqlite3 "$work/out-strip/db.sqlite3" 'PRAGMA integrity_check;')" = "ok"
            test "$(sqlite3 "$work/out-strip/db.sqlite3" 'SELECT count(*) FROM ciphers;')" = "1"
            test "$(sqlite3 "$work/out-strip/db.sqlite3" 'SELECT count(*) FROM twofactor;')" = "0"
            test "$(cat "$work/out-strip/attachments/test.txt")" = "attachment-payload"
            test -f "$work/out-strip/rsa_key.pem"
            test ! -e "$work/out-strip/config.json"

            vaultwarden-recover stage \
              --restic-password-file "$work/restic-pw" \
              --repo "$work/repo" \
              --sqlite-path "$work/src/var/backups/sqlite/vaultwarden.sqlite3" \
              --data-path "$work/src/var/lib/vaultwarden" \
              --keep-config-json \
              --out-dir "$work/out-keep"

            test "$(sqlite3 "$work/out-keep/db.sqlite3" 'SELECT count(*) FROM twofactor;')" = "2"
            test -f "$work/out-keep/config.json"

            touch "$out"
          '';
    };
}

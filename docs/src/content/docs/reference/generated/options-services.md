---
title: Service and System Options
description: Generated NixOS and Darwin module option reference for non-router my.* options.
---

Auto-generated from NixOS and Darwin `modules/**/*.nix` via `nixosOptionsDoc`. Regenerate with `bin/gen-docs-reference.sh`.

## System, Workstations and User

### `my.desktop`

#### `my.desktop.enable`

Whether to enable desktop workstation profile (GUI applications and roaming workstation defaults).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/system/base.nix`

### `my.remoteDeploy`

#### `my.remoteDeploy.enable`

Whether to enable key-only root SSH login (lib.my.deploySshKeys) and Nix PATH for remote deploy-rs activation.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/system/base.nix`

### `my.pperanich`

#### `my.pperanich.deploySshPrivateKey`

Deploy private_keys/pperanich to ~/.ssh/id_ed25519 via system sops. Off: each workstation keeps its own key on disk.

- **Type**: `boolean`
- **Default**: `false`
- **Declared in**: `modules/users/pperanich.nix`

#### `my.pperanich.desktop`

Whether to include desktop applications and fonts in pperanich's home environment

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/users/pperanich.nix`

#### `my.pperanich.passwordHashSecret`

Optional sops secret name containing mkpasswd -m yescrypt/sha-512 hash for interactive sudo.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"passwords/pperanich"`
- **Platform**: NixOS
- **Declared in**: `modules/users/pperanich.nix`

#### `my.pperanich.trustedNixUser`

Grant nix.settings.trusted-users to pperanich. A trusted Nix user is root-equivalent on the host.

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/users/pperanich.nix`

### `my.rex`

#### `my.rex.loginServer.enable`

Whether to enable the Rex login server on this host's tailnet addresses.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/shell/rex.nix`

#### `my.rex.loginServer.port`

Tailnet TCP port of the Rex login server. Clients connect to `http://<host>.<tailnet>:<port>`.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `7297`
- **Platform**: NixOS
- **Declared in**: `modules/shell/rex.nix`

#### `my.rex.loginServer.principals`

Tailnet identities this host admits. User modules map them to their account; the tailnet ACL must also let them reach the port.

- **Type**: `list of string`
- **Platform**: NixOS
- **Declared in**: `modules/shell/rex.nix`

**Default:**

```nix
[
  "tailscale:tag:admin"
]
```

**Example:**

```nix
[
  "tailscale:tag:admin"
  "tailscale:tag:mobile"
]
```

### `my.colima`

#### `my.colima.cpus`

Override Colima VM CPU count (null uses colima.yaml default).

- **Type**: `null or signed integer`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/colima.nix`

#### `my.colima.disk`

Override Colima VM disk size in GiB (null uses colima.yaml default).

- **Type**: `null or signed integer`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/colima.nix`

#### `my.colima.memory`

Override Colima VM memory in GiB (null uses colima.yaml default).

- **Type**: `null or signed integer`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/colima.nix`

### `my.wirelessClient`

#### `my.wirelessClient.passphraseSecret`

sops key holding the network's WPA passphrase.

- **Type**: `string`
- **Example**: `"wifi_passphrase"`
- **Platform**: NixOS
- **Declared in**: `modules/system/wireless-client.nix`

#### `my.wirelessClient.ssid`

SSID of the WPA network to join.

- **Type**: `string`
- **Example**: `"HomeNet"`
- **Platform**: NixOS
- **Declared in**: `modules/system/wireless-client.nix`

## Tailnet, VPN and Cloudflare

### `my.tailscale`

#### `my.tailscale.acceptDns`

Accept Headscale split MagicDNS (`100.100.100.100`) on admin workstations (holding `tag:admin` -&gt; `*:*`); disabled on the router, WSL, and always-on LAN servers (which resolve `*.pp-ts` via the router's Unbound forward zone without injecting `tailscale0` per-link search domains into `systemd-resolved`).

- **Type**: `boolean`
- **Declared in**: `modules/system/tailscale.nix`

**Default:**

```nix
!(config.my.router.enable or false) && (pkgs.stdenv.hostPlatform.isDarwin || ((config.my.desktop.enable or false) && (config.services.resolved.enable or false)))
```

#### `my.tailscale.authKeySecret`

Optional sops secret name containing a Headscale pre-auth key for unattended enrollment.

- **Type**: `null or string`
- **Default**: `null`
- **Declared in**: `modules/system/tailscale.nix`

#### `my.tailscale.disableTaildrop`

Disable Taildrop file receive (enabled on desktops, disabled on headless servers).

- **Type**: `boolean`
- **Default**: `!(config.my.desktop.enable or true)`
- **Declared in**: `modules/system/tailscale.nix`

#### `my.tailscale.enable`

Enable Tailscale mesh VPN client connected to self-hosted Headscale.

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/system/tailscale.nix`

#### `my.tailscale.expectedIpv4`

Expected Tailscale IPv4 address. When set, tailscale-headscale-up and a periodic systemd check fail loudly if the enrolled node receives a different IPv4.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"100.64.0.1"`
- **Declared in**: `modules/system/tailscale.nix`

#### `my.tailscale.expectedIpv6`

Expected Tailscale IPv6 address. When set, tailscale-headscale-up and a periodic systemd check fail loudly if the enrolled node receives a different IPv6.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"fd7a:115c:a1e0::1"`
- **Declared in**: `modules/system/tailscale.nix`

#### `my.tailscale.extraUpFlags`

Additional flags passed to `tailscale up`.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/system/tailscale.nix`

#### `my.tailscale.loginServer`

Self-hosted Headscale coordination server URL.

- **Type**: `string`
- **Default**: `"https://hs.${lib.my.homelab.publicDomain}:9443"`
- **Declared in**: `modules/system/tailscale.nix`

#### `my.tailscale.magicDnsSuffix`

Tailnet MagicDNS search domain suffix.

- **Type**: `string`
- **Default**: `"pp-ts"`
- **Declared in**: `modules/system/tailscale.nix`

#### `my.tailscale.openFirewall`

Open Tailscale UDP port in standard NixOS firewall (disabled on router which uses custom nftables).

- **Type**: `boolean`
- **Default**: `!(config.my.router.enable or false)`
- **Declared in**: `modules/system/tailscale.nix`

### `my.headscale`

#### `my.headscale.baseDomain`

MagicDNS base domain for tailnet nodes (must differ from domain).

- **Type**: `string`
- **Default**: `"pp-ts"`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.devGiteaPort`

Dedicated LAN + tailnet HTTPS port on the router exposing Gitea alone to confined hosts.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `8444`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.domain`

Public FQDN for the Headscale coordination server.

- **Type**: `string`
- **Default**: `"hs.${lib.my.homelab.publicDomain}"`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.enable`

Whether to enable self-hosted Headscale Tailscale control plane.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.extraAcls`

Host-specific ACLs appended to the default Headscale policy.

- **Type**: `list of (attribute set)`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.extraRecords`

Static DNS records pushed to Tailscale clients via `dns.extra_records` with matching empty split-DNS routes.

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.extraRecords.*.name`

FQDN answered directly by MagicDNS (`100.100.100.100`).

- **Type**: `string`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.extraRecords.*.type`

DNS record type (must match nixpkgs `services.headscale.settings.dns.extra_records`).

- **Type**: `one of "A", "AAAA"`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.extraRecords.*.value`

Target tailnet IPv4 or IPv6 address.

- **Type**: `string`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.listenAddress`

Local address for Headscale HTTP listener.

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.listenPort`

Local port for Headscale HTTP listener.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `8085`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.metricsPort`

Local loopback port for Headscale Prometheus metrics.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `9095`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.nameservers`

Global DNS nameservers advertised to Tailscale clients (empty when override_local_dns is false).

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.policy`

Declarative Headscale zero-trust ACL policy (serialized as JSON).

- **Type**: `attribute set`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

**Default:**

```nix
{
  acls = [
    {
      action = "accept";
      dst = [
        "*:*"
      ];
      src = [
        "tag:admin"
      ];
    }
    {
      action = "accept";
      dst = [
        "tag:router:22"
        "tag:router:53"
        "tag:router:443"
        "tag:router:8444"
        "tag:nas:22"
        "tag:nas:443"
        "tag:dev:22"
      ];
      src = [
        "tag:agent-host"
      ];
    }
    {
      action = "accept";
      dst = [
        "tag:admin:7297"
        "tag:agent-host:443"
        "tag:agent-host:7297"
        "tag:agent-host:7298"
        "tag:router:53"
        "tag:router:443"
        "tag:router:7297"
        "tag:nas:443"
        "tag:nas:7297"
        "tag:dev:7297"
        "tag:dev:7298"
      ];
      src = [
        "tag:mobile"
      ];
    }
    {
      action = "accept";
      dst = [
        "tag:router:53"
        "tag:router:8444"
      ];
      src = [
        "tag:dev"
      ];
    }
    {
      action = "accept";
      dst = [
        "tag:router:53"
      ];
      src = [
        "tag:iot"
        "tag:server"
      ];
    }
    {
      action = "accept";
      dst = [
        "tag:nas:22"
        "tag:nas:443"
        "tag:agent-host:443"
      ];
      proto = "tcp";
      src = [
        "tag:router"
      ];
    }
  ];
  groups = {
    "group:admin" = [
      "pperanich@"
    ];
  };
  tagOwners = {
    "tag:admin" = [
      "group:admin"
    ];
    "tag:agent-host" = [
      "group:admin"
    ];
    "tag:dev" = [
      "group:admin"
    ];
    "tag:iot" = [
      "group:admin"
    ];
    "tag:mobile" = [
      "group:admin"
    ];
    "tag:nas" = [
      "group:admin"
    ];
    "tag:router" = [
      "group:admin"
    ];
    "tag:server" = [
      "group:admin"
    ];
  };
}
```

#### `my.headscale.publicPort`

Public HTTPS port terminated by the reverse proxy.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `9443`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.routerTailscaleIpv4`

Sequential Tailscale IPv4 assigned to the router (first enrolled node).

- **Type**: `string`
- **Default**: `"100.64.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.routerTailscaleIpv6`

Sequential Tailscale ULA IPv6 assigned to the router (first enrolled node).

- **Type**: `string`
- **Default**: `"fd7a:115c:a1e0::1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

#### `my.headscale.splitDns`

Split-DNS domain to nameserver map forwarded over Tailscale (`dns.nameservers.split`).

- **Type**: `attribute set of list of string`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/headscale.nix`

### `my.headplane`

#### `my.headplane.cookieSecretSecret`

sops key holding the 32-character session cookie secret.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"headplane-cookie-secret"`
- **Platform**: NixOS
- **Declared in**: `modules/services/headplane.nix`

#### `my.headplane.domain`

Public FQDN the reverse proxy serves Headplane on.

- **Type**: `string`
- **Example**: `"headplane.example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/headplane.nix`

#### `my.headplane.enable`

Whether to enable Headplane web UI for Headscale.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/headplane.nix`

#### `my.headplane.listenAddress`

Address Headplane binds to.

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/headplane.nix`

#### `my.headplane.port`

Local port Headplane listens on.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `3002`
- **Platform**: NixOS
- **Declared in**: `modules/services/headplane.nix`

### `my.protonvpn`

#### `my.protonvpn.autostart`

Automatically start the ProtonVPN tunnel at boot.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.dns.addresses`

DNS server addresses provided by ProtonVPN.

- **Type**: `list of string`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

**Default:**

```nix
[
  "10.2.0.1"
]
```

#### `my.protonvpn.dns.enable`

Use ProtonVPN's DNS servers (prevents DNS leaks).

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.enable`

Whether to enable ProtonVPN WireGuard tunnel.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.endpoint.ip`

IP address of the ProtonVPN server (from your WireGuard config).

- **Type**: `string`
- **Example**: `"193.148.18.68"`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.endpoint.port`

Port of the ProtonVPN server endpoint.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `51820`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.endpoint.publicKey`

WireGuard public key of the ProtonVPN server (from your config).

- **Type**: `string`
- **Example**: `"abc123...="`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.interface.ip`

Local tunnel IP address (from your ProtonVPN WireGuard config).

- **Type**: `string`
- **Default**: `"10.2.0.2/32"`
- **Example**: `"10.2.0.2/32"`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.interface.name`

Name of the WireGuard network interface (max 15 characters).

- **Type**: `string`
- **Default**: `"protonvpn"`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.interface.privateKeyFile`

Path to the WireGuard private key file, e.g. a sops-nix secret.
Required when the module is enabled.

- **Type**: `null or absolute path`
- **Default**: `null`
- **Example**: `"/run/secrets/protonvpn-key"`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.killSwitch`

Kill switch mode for host-mode VPN.

- "none": No kill switch. Traffic routes normally if VPN drops.
- "iptables": Inline iptables rules added in postUp, removed in preDown.
  If the VPN drops, non-VPN traffic is rejected. Stopping the service
  restores normal routing.
- "persistent": A dedicated systemd service installs an iptables chain
  that survives VPN restarts. Traffic is blocked even between VPN stop
  and start. LAN (RFC1918), Tailscale/Headscale IPv4 overlay
  (100.64.0.0/10), ULA IPv6 (LAN + Headscale fd7a:115c:a1e0::/48),
  loopback, and the VPN endpoint are always allowed.

Only applies in host mode. For namespace mode, services are inherently
isolated — they can only reach the network through the VPN.

- **Type**: `one of "none", "iptables", "persistent"`
- **Default**: `"none"`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.mode`

Operating mode for the VPN tunnel.

- "host": All host traffic routes through the VPN (wg-quick with default route).
  Suitable when the entire machine should be behind ProtonVPN.
- "namespace": The VPN runs inside a network namespace using raw wg/ip commands.
  Only services explicitly confined to the namespace use the VPN. Host traffic
  is unaffected.

- **Type**: `one of "host", "namespace"`
- **Default**: `"host"`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.mtu`

MTU for the WireGuard interface. When null, the kernel default is used
(typically 1420 for WireGuard). Lower values may help on networks with
smaller MTU (e.g., PPPoE, some mobile carriers).

- **Type**: `null or signed integer`
- **Default**: `null`
- **Example**: `1420`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.namespace.confinedServices`

Services to confine inside the ProtonVPN network namespace.
Each service will have its NetworkNamespacePath set and will
only be able to reach the network through the VPN tunnel.

- **Type**: `attribute set of (submodule)`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.namespace.confinedServices.<name>.serviceUnit`

Name of the systemd service to confine (without .service suffix).
This service will be moved into the VPN namespace.

- **Type**: `string`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.namespace.confinedServices.<name>.socketProxy`

Socket proxies to expose namespace ports on the host.
Keys are host bind addresses (addr:port), values are namespace
target addresses (addr:port). Uses socat to bridge across the
network namespace boundary (TCP only).

- **Type**: `attribute set of string`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

**Example:**

```nix
{
  "0.0.0.0:9091" = "127.0.0.1:9091";
}
```

#### `my.protonvpn.namespace.name`

Name of the network namespace (used for /var/run/netns/&lt;name&gt;).

- **Type**: `string`
- **Default**: `"protonvpn"`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

#### `my.protonvpn.verify.enable`

Whether to enable on-demand VPN verification service (systemctl start protonvpn-verify).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/protonvpn.nix`

### `my.cloudflare`

#### `my.cloudflare.accountIdSecret`

sops key holding the account ID. Required by cf-tunnel-dns-sync and
cf-access-sync; leave null when only DNS or Caddy consume these
credentials.

- **Type**: `null or string`
- **Default**: `null`
- **Declared in**: `modules/services/cloudflare-credentials.nix`

#### `my.cloudflare.apiTokenSecret`

sops key holding the Zone:DNS:Edit + Zone:Zone:Read API token.

- **Type**: `string`
- **Default**: `"cloudflare-api-token"`
- **Declared in**: `modules/services/cloudflare-credentials.nix`

#### `my.cloudflare.enable`

Whether to enable shared Cloudflare API credentials.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/services/cloudflare-credentials.nix`

#### `my.cloudflare.envFile`

Read-only. Env file defining CLOUDFLARE_API_TOKEN (and CLOUDFLARE_ACCOUNT_ID when accountIdSecret is set).

- **Type**: `null or absolute path`
- **Default**: the generated env file, or `null` when disabled
- **Read-only**: yes
- **Declared in**: `modules/services/cloudflare-credentials.nix`

#### `my.cloudflare.restartUnits`

Units restarted when the credentials change. Consumers append
themselves, so a rotated token takes effect on the next activation
instead of at the next reboot.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-credentials.nix`

### `my.cloudflareDns`

#### `my.cloudflareDns.enable`

Whether to enable Declarative Cloudflare DNS sync.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-dns.nix`

#### `my.cloudflareDns.environmentFile`

Env file defining CLOUDFLARE_API_TOKEN. Defaults to the shared file
built by my.cloudflare; set it only to bypass that.

- **Type**: `null or absolute path`
- **Default**: `config.my.cloudflare.envFile`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-dns.nix`

#### `my.cloudflareDns.interval`

How often to sync DNS records (systemd timer interval).

- **Type**: `string`
- **Default**: `"12h"`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-dns.nix`

#### `my.cloudflareDns.records`

DNS records to sync. Only records tagged `managed-by:cf-dns`
are touched — other records (e.g. dyndns) are left alone.

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-dns.nix`

#### `my.cloudflareDns.records.*.content`

Record value (IP address, hostname, etc).

- **Type**: `string`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-dns.nix`

#### `my.cloudflareDns.records.*.name`

Fully qualified domain name.

- **Type**: `string`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-dns.nix`

#### `my.cloudflareDns.records.*.proxied`

Whether to proxy through Cloudflare.

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-dns.nix`

#### `my.cloudflareDns.records.*.ttl`

TTL in seconds.

- **Type**: `signed integer`
- **Default**: `300`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-dns.nix`

#### `my.cloudflareDns.records.*.type`

DNS record type.

- **Type**: `one of "A", "AAAA", "CNAME", "MX", "TXT"`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-dns.nix`

#### `my.cloudflareDns.zone`

Cloudflare zone (domain) to manage records in.

- **Type**: `string`
- **Example**: `"example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-dns.nix`

### `my.cloudflareTunnel`

#### `my.cloudflareTunnel.credentialsSecret`

sops secret holding the cloudflared tunnel credentials JSON. The tunnel restarts when it changes.

- **Type**: `string`
- **Example**: `"cloudflared-tunnel-credentials"`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-tunnel.nix`

#### `my.cloudflareTunnel.default`

Catch-all rule for unmatched requests (required by cloudflared)

- **Type**: `string`
- **Default**: `"http_status:404"`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-tunnel.nix`

#### `my.cloudflareTunnel.enable`

Whether to enable Cloudflare Tunnel for public service exposure.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-tunnel.nix`

#### `my.cloudflareTunnel.environmentFile`

Env file defining CLOUDFLARE_API_TOKEN, used by the CNAME sync job.
Defaults to the shared file built by my.cloudflare.

- **Type**: `null or absolute path`
- **Default**: `config.my.cloudflare.envFile`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-tunnel.nix`

#### `my.cloudflareTunnel.ingress`

Hostname to backend origin mapping

- **Type**: `attribute set of string`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-tunnel.nix`

**Example:**

```nix
{
  "vault.example.com" = "http://localhost:8222";
}
```

#### `my.cloudflareTunnel.tunnelId`

Cloudflare tunnel UUID (from `cloudflared tunnel create`)

- **Type**: `string`
- **Example**: `"xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-tunnel.nix`

#### `my.cloudflareTunnel.tunnelName`

Cloudflare tunnel name (must match the name used during `cf tunnel sync`)

- **Type**: `string`
- **Example**: `"homelab"`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-tunnel.nix`

#### `my.cloudflareTunnel.zone`

Cloudflare zone for tunnel CNAME records

- **Type**: `string`
- **Example**: `"example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-tunnel.nix`

### `my.caddyDns01`

#### `my.caddyDns01.crowdsecBouncer`

Whether to enable CrowdSec HTTP bouncer plugin compiled into Caddy.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/caddy-dns01.nix`

#### `my.caddyDns01.enable`

Whether to enable Caddy with Cloudflare DNS-01 certificates.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/services/caddy-dns01.nix`

#### `my.caddyDns01.globalConfig`

Global Caddyfile directives added inside the top-level options block.

- **Type**: `strings concatenated with "\n"`
- **Default**: `"auto_https disable_redirects"`
- **Platform**: Darwin
- **Declared in**: `modules/services/caddy-dns01.nix`

#### `my.caddyDns01.logDir`

Log directory for Caddy stdout/stderr logs.

- **Type**: `string`
- **Default**: `"/var/log/caddy"`
- **Platform**: Darwin
- **Declared in**: `modules/services/caddy-dns01.nix`

#### `my.caddyDns01.placeholders`

Read-only Caddy env-var placeholders for each key in my.caddyDns01.secrets.

- **Type**: `attribute set of string`
- **Default**: `{ }`
- **Read-only**: yes
- **Declared in**: `modules/services/caddy-dns01.nix`

#### `my.caddyDns01.secrets`

sops keys rendered into Caddy's EnvironmentFile; reference via placeholders.&lt;key&gt;.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/services/caddy-dns01.nix`

**Example:**

```nix
[
  "sunshine-basic-auth"
]
```

#### `my.caddyDns01.stateDir`

Persistent state directory for Caddy ACME certificates and config.

- **Type**: `string`
- **Default**: `"/var/lib/caddy"`
- **Platform**: Darwin
- **Declared in**: `modules/services/caddy-dns01.nix`

#### `my.caddyDns01.virtualHosts`

Virtual hosts served by the Darwin Caddy daemon.

- **Type**: `attribute set of (submodule)`
- **Default**: `{ }`
- **Platform**: Darwin
- **Declared in**: `modules/services/caddy-dns01.nix`

#### `my.caddyDns01.virtualHosts.<name>.accessLog`

Write rotated JSON access logs for this virtual host.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/caddy-dns01.nix`

#### `my.caddyDns01.virtualHosts.<name>.extraConfig`

Caddyfile body for this virtual host.

- **Type**: `strings concatenated with "\n"`
- **Default**: `""`
- **Platform**: Darwin
- **Declared in**: `modules/services/caddy-dns01.nix`

#### `my.caddyDns01.virtualHosts.<name>.listenAddresses`

Optional explicit bind addresses for this virtual host.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/caddy-dns01.nix`

### `my.splitHorizonProxy`

#### `my.splitHorizonProxy.enable`

Whether to enable pluggable split-horizon upstream TLS proxy registration.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/split-horizon-proxy.nix`

#### `my.splitHorizonProxy.services`

Split-horizon services hosted on LAN peers and re-proxied over TLS for tailnet clients.

- **Type**: `attribute set of (submodule)`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/split-horizon-proxy.nix`

#### `my.splitHorizonProxy.services.<name>.blackboxAuth`

The service answers 401 without a login, so its Blackbox probe expects a 401.

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/split-horizon-proxy.nix`

#### `my.splitHorizonProxy.services.<name>.blackboxPath`

HTTP path probed by Blackbox (empty string probes root; null disables probing).

- **Type**: `null or string`
- **Default**: `""`
- **Example**: `"/healthz"`
- **Platform**: NixOS
- **Declared in**: `modules/services/split-horizon-proxy.nix`

#### `my.splitHorizonProxy.services.<name>.domain`

Public FQDN proxied to the upstream LAN host.

- **Type**: `string`
- **Default**: `<name>`
- **Example**: `"argocd.example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/split-horizon-proxy.nix`

#### `my.splitHorizonProxy.services.<name>.extraConfig`

Additional Caddyfile directives appended inside the re-proxy virtual host.

- **Type**: `strings concatenated with "\n"`
- **Default**: `""`
- **Platform**: NixOS
- **Declared in**: `modules/services/split-horizon-proxy.nix`

#### `my.splitHorizonProxy.services.<name>.giteaWebhook`

Add domain and upstreamIp to my.gitea.webhook.allowedHostList.

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/split-horizon-proxy.nix`

#### `my.splitHorizonProxy.services.<name>.upstreamHost`

LAN hostname dialed over HTTPS with tls_server_name set to domain.

- **Type**: `string`
- **Example**: `"host.home.arpa"`
- **Platform**: NixOS
- **Declared in**: `modules/services/split-horizon-proxy.nix`

#### `my.splitHorizonProxy.services.<name>.upstreamIp`

LAN IPv4 address returned by split-horizon Unbound DNS.

- **Type**: `string`
- **Example**: `"10.0.0.50"`
- **Platform**: NixOS
- **Declared in**: `modules/services/split-horizon-proxy.nix`

## Observability and Logging

### `my.observability`

#### `my.observability.alerts.carrierInterfaces`

Interfaces to alert on for sustained carrier loss and link flapping

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

**Example:**

```nix
[
  "enp1s0f1np1"
]
```

#### `my.observability.alerts.deadman.pingUrlFile`

File containing a healthchecks.io ping URL, hit every 5 minutes; missed pings alert externally when this host is down

- **Type**: `null or absolute path`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.alerts.email.from`

Envelope sender for alert emails; domain must be accepted by the local SMTP relay

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"alerts@example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.alerts.email.to`

Deliver Prometheus alerts to this address via Alertmanager (null sends no email)

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.alerts.externalUrl`

External URL used for Alertmanager links in notifications

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"https://alerts.example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.alerts.isolatedInterfaces`

Isolated VLAN interfaces whose blocked internal HTTPS attempts trigger Loki alerts

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

**Example:**

```nix
[
  "br-iot"
  "br-guest"
]
```

#### `my.observability.alerts.webhook.enable`

Whether to enable forwarding Alertmanager alerts to a signed webhook endpoint via loopback bridge.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.alerts.webhook.listenPort`

Loopback HTTP port where the Alertmanager bridge listens.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `9097`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.alerts.webhook.secretSecret`

SOPS key holding the HMAC V2 secret shared with the webhook receiver.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.alerts.webhook.sendResolved`

Whether Alertmanager forwards resolved notifications to the webhook.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.alerts.webhook.targetUrl`

Destination HTTPS webhook URL for the Alertmanager bridge.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.blackbox.authHttpTargets`

HTTP endpoints behind basic auth, probed in the same job; a 401 counts as up.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.blackbox.httpTargets`

HTTP endpoints to probe with blackbox exporter

- **Type**: `list of string`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

**Default:**

```nix
[
  "https://grafana.prestonperanich.com"
]
```

#### `my.observability.blackbox.proxyCanary.serverName`

TLS SNI and Host header for the proxy canary probe

- **Type**: `string`
- **Default**: `""`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.blackbox.proxyCanary.url`

IP-literal URL probing the router-to-NAS proxy path that tailnet clients traverse

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"https://[fd00::1]/web/"`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.caddyTargets`

Additional Caddy Prometheus metrics targets to scrape

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

**Example:**

```nix
[
  "pp-nas1:9641"
]
```

#### `my.observability.dropMonitor.enable`

Whether to enable per-reason packet drop metrics via the kfree_skb tracepoint.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.dropMonitor.interfaces`

Interfaces to count dropped packets on, labeled by kernel drop reason

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

**Example:**

```nix
[
  "br-lan"
  "br-main"
]
```

#### `my.observability.enable`

Whether to enable local observability stack.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.extraAlertRules`

Additional Prometheus alert rules merged into the observability rule group

- **Type**: `list of (attribute set)`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.extraDashboards`

Additional Grafana dashboards (filename -&gt; JSON path) provisioned alongside built-in dashboards

- **Type**: `attribute set of absolute path`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.extraJournalUnits`

Additional systemd unit base names (without .service) shipped by Alloy to Loki

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.extraLocalTargets`

Additional loopback Prometheus targets scraped with friendlyInstance and monitored by ObservabilityTargetDown

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.extraLocalTargets.*.job`

Prometheus job name (must be unique on this host)

- **Type**: `string`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.extraLocalTargets.*.path`

HTTP metrics path to scrape

- **Type**: `string`
- **Default**: `"/metrics"`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.extraLocalTargets.*.port`

Loopback TCP port exposing Prometheus metrics

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.extraLokiAlertRules`

Additional Loki ruler alert rules merged into the site-access-security rule group

- **Type**: `list of (attribute set)`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.grafana.hostname`

Grafana hostname exposed through the local Caddy instance

- **Type**: `string`
- **Default**: `"grafana.prestonperanich.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.loki.listenAddress`

Loki HTTP listen address; widen (with a firewall rule) to accept log pushes from other fleet hosts

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.loki.retentionPeriod`

Loki retention window

- **Type**: `string`
- **Default**: `"168h"`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.nodeTargets`

Additional node exporter targets to scrape for host metrics

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

**Example:**

```nix
[
  "pp-nas1.home.arpa:9100"
]
```

#### `my.observability.prometheus.retentionTime`

Prometheus data retention window

- **Type**: `string`
- **Default**: `"14d"`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.smartctlTargets`

smartctl exporter targets to scrape for disk health

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

**Example:**

```nix
[
  "pp-nas1.home.arpa:9633"
]
```

#### `my.observability.unpoller.controllerUrl`

URL of the UniFi controller to poll

- **Type**: `string`
- **Default**: `"https://127.0.0.1:8443"`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.unpoller.enable`

Whether to enable UniFi metrics collection via unpoller.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.unpoller.passwordFile`

Path to file containing the unpoller user's password

- **Type**: `absolute path`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

#### `my.observability.unpoller.user`

Read-only UniFi controller user for metrics collection

- **Type**: `string`
- **Default**: `"unpoller"`
- **Platform**: NixOS
- **Declared in**: `modules/services/observability.nix`

### `my.nodeMetrics`

#### `my.nodeMetrics.enable`

Whether to enable node exporter for Prometheus scraping.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/node-metrics.nix`

#### `my.nodeMetrics.listenAddress`

Address for the node exporter to listen on

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/node-metrics.nix`

#### `my.nodeMetrics.openFirewall`

Open the firewall for the node exporter (needed when scraped from another host)

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/node-metrics.nix`

#### `my.nodeMetrics.port`

Port for the node exporter

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `9100`
- **Platform**: NixOS
- **Declared in**: `modules/services/node-metrics.nix`

### `my.smartMonitoring`

#### `my.smartMonitoring.enable`

Whether to enable SMART disk health monitoring (smartd + smartctl exporter).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/smart-monitoring.nix`

#### `my.smartMonitoring.listenAddress`

Address for the smartctl exporter to listen on

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/smart-monitoring.nix`

#### `my.smartMonitoring.openFirewall`

Open the firewall for the smartctl exporter (needed when scraped from another host)

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/smart-monitoring.nix`

#### `my.smartMonitoring.port`

Port for the smartctl exporter

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `9633`
- **Platform**: NixOS
- **Declared in**: `modules/services/smart-monitoring.nix`

### `my.logShipping`

#### `my.logShipping.keepUnits`

Systemd unit name regex fragments (without .service) whose journal entries are shipped.

- **Type**: `list of string`
- **Platform**: NixOS
- **Declared in**: `modules/services/log-shipping.nix`

**Default:**

```nix
[
  "sshd"
  "smartd"
]
```

#### `my.logShipping.lokiUrl`

Base URL of the Loki instance to push logs to.

- **Type**: `string`
- **Example**: `"http://10.0.0.1:3100"`
- **Platform**: NixOS
- **Declared in**: `modules/services/log-shipping.nix`

### `my.caddyLogShipping`

#### `my.caddyLogShipping.enable`

Whether to enable ship Caddy JSON access logs to Loki via Grafana Alloy.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/caddy-log-shipping.nix`

#### `my.caddyLogShipping.isolatedPrefixes`

Map of isolated network label to client IP prefixes.

- **Type**: `attribute set of list of string`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/caddy-log-shipping.nix`

**Example:**

```nix
{
  guest = [
    "10.0.30."
  ];
  iot = [
    "10.0.20."
  ];
}
```

#### `my.caddyLogShipping.lanPrefixes`

Client IP prefixes classified as trusted LAN.

- **Type**: `list of string`
- **Platform**: NixOS
- **Declared in**: `modules/services/caddy-log-shipping.nix`

**Default:**

```nix
[
  "10.0.0."
  "fe80:"
]
```

#### `my.caddyLogShipping.logDir`

Directory containing Caddy JSON access logs.

- **Type**: `string`
- **Default**: `config.services.caddy.logDir`
- **Platform**: NixOS
- **Declared in**: `modules/services/caddy-log-shipping.nix`

#### `my.caddyLogShipping.lokiUrl`

Base URL of the Loki instance to push Caddy access logs to.

- **Type**: `string`
- **Example**: `"http://10.0.0.1:3100"`
- **Platform**: NixOS
- **Declared in**: `modules/services/caddy-log-shipping.nix`

#### `my.caddyLogShipping.retryForever`

Retry Loki pushes indefinitely so transient receiver outages do not drop logs.

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/caddy-log-shipping.nix`

#### `my.caddyLogShipping.tailnetV6Prefix`

Tailnet IPv6 ULA prefix classified as tailnet.

- **Type**: `string`
- **Default**: `"fd7a:115c:a1e0:"`
- **Platform**: NixOS
- **Declared in**: `modules/services/caddy-log-shipping.nix`

## Backups

### `my.backup`

#### `my.backup.borgClient.enable`

Whether to enable append-only Borg client that pushes this host's data to a Borg server.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-client.nix`

#### `my.backup.borgClient.exclude`

Exclude patterns, typically live SQLite files covered by the snapshots in sqliteBackupDir.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-client.nix`

#### `my.backup.borgClient.jobName`

Name of the Borg job; the unit is borgbackup-job-&lt;jobName&gt;.service.

- **Type**: `string`
- **Default**: `"remote"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-client.nix`

#### `my.backup.borgClient.metricsDir`

Node-exporter textfile collector directory for borg_last_success_timestamp_seconds.

- **Type**: `absolute path`
- **Default**: `"/var/lib/prometheus-node-exporter-text"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-client.nix`

#### `my.backup.borgClient.passphraseSecret`

sops secret key containing the Borg repository passphrase.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"borg-router-passphrase"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-client.nix`

#### `my.backup.borgClient.paths`

Paths to include in the nightly Borg archive.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-client.nix`

#### `my.backup.borgClient.repo`

Remote Borg repository URL.

- **Type**: `string`
- **Example**: `"ssh://borg@nas.home.arpa/tank/backups/borg/router"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-client.nix`

#### `my.backup.borgClient.serverHostKey`

Optional known_hosts line pinning the Borg server's SSH host public key for BORG_RSH.
When null, ssh verifies against system-wide `/etc/ssh/ssh_known_hosts` with
`StrictHostKeyChecking=yes`.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"nas.home.arpa ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA..."`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-client.nix`

#### `my.backup.borgClient.sshKeySecret`

sops secret key containing the dedicated SSH private key for append-only Borg access.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"borg-router-ssh-key"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-client.nix`

#### `my.backup.borgClient.startAt`

systemd calendar schedule for the Borg job.

- **Type**: `string`
- **Default**: `"*-*-* 02:00:00"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-client.nix`

#### `my.backup.borgServer.authorizedKeys`

Client SSH public keys restricted to `borg serve --append-only`.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-server.nix`

#### `my.backup.borgServer.enable`

Whether to enable append-only Borg repository server for one client.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-server.nix`

#### `my.backup.borgServer.path`

Filesystem path storing the append-only Borg repository.

- **Type**: `absolute path`
- **Example**: `"/tank/backups/borg/router"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-server.nix`

#### `my.backup.borgServer.repoName`

Name of the Borg repository; the unit is borgbackup-repo-&lt;repoName&gt;.service.

- **Type**: `string`
- **Example**: `"router"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/borg-server.nix`

#### `my.backup.gcsWorm.enable`

Whether to enable Restic offsite backup to a GCS bucket with Object Versioning + Soft Delete.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gcs.nix`

#### `my.backup.gcsWorm.enablePrune`

Whether to run `restic forget --prune` after backup. Bucket protection uses
GCS Object Versioning + 30-day Soft Delete (rather than a bucket-wide Retention
Policy, which blocks restic's 5-minute lock-file refresh DELETEs), so live object
deletes move superseded packs to noncurrent/soft-deleted generations for 30 days.

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gcs.nix`

#### `my.backup.gcsWorm.exclude`

Exclude patterns for GCS WORM Restic backup.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gcs.nix`

#### `my.backup.gcsWorm.gcsCredentialsSecret`

sops secret key containing the GCP service account JSON credentials.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"gcs-worm-sa-key"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gcs.nix`

#### `my.backup.gcsWorm.initialize`

Create the repository if none exists at `repository`. Leave off once it exists: a mistyped
bucket path would otherwise start a new empty repository and keep succeeding. Initialise
by hand instead, with `restic-gcs-worm init` on the host.

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gcs.nix`

#### `my.backup.gcsWorm.passwordSecret`

sops secret key containing the Restic repository password.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"restic-gcs-worm-password"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gcs.nix`

#### `my.backup.gcsWorm.paths`

Paths backed up to GCS WORM storage.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gcs.nix`

#### `my.backup.gcsWorm.pruneOpts`

Retention arguments passed to `restic forget --prune` when enablePrune is true.

- **Type**: `list of string`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gcs.nix`

**Default:**

```nix
[
  "--keep-daily 7"
  "--keep-weekly 4"
  "--keep-monthly 12"
]
```

#### `my.backup.gcsWorm.repository`

GCS Restic repository URI (bucket protected by Object Versioning + 30d Soft Delete + IAM delete deny).

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"gs:pp-homelab-worm-backups:/"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gcs.nix`

#### `my.backup.gcsWorm.timerConfig`

systemd timer configuration for GCS WORM Restic backup.

- **Type**: `attribute set of (systemd option)`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gcs.nix`

**Default:**

```nix
{
  OnCalendar = "03:00";
  Persistent = true;
  RandomizedDelaySec = "30m";
}
```

#### `my.backup.googleDrive.checkReadDataSubset`

After each backup, run `restic check --read-data-subset=<this>`; null skips the check.

- **Type**: `null or string`
- **Default**: `"2%"`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.enable`

Whether to enable Restic offsite backup to Google Drive via rclone.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.exclude`

Patterns excluded from Google Drive Restic backups.

- **Type**: `list of string`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

**Default:**

```nix
[
  ".git/objects/pack/*.idx.tmp"
  "node_modules"
  "target"
  ".direnv"
  ".cache"
  "Library/Caches"
  ".colima"
  ".orbstack"
  ".Trash"
  "/nix"
]
```

#### `my.backup.googleDrive.freshnessChecks`

Inputs produced by other jobs (database dumps) that must be fresh, or the run fails instead of uploading stale data.

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

**Example:**

```nix
[
  {
    maxAgeHours = 26;
    name = "all.sql.*";
    path = "/tank/backups/postgres";
  }
]
```

#### `my.backup.googleDrive.freshnessChecks.*.maxAgeHours`

Fail the run when the newest matching file is older than this.

- **Type**: `positive integer, meaning >0`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.freshnessChecks.*.minBytes`

Smallest size that counts, so an empty file left by a failed job does not pass.

- **Type**: `positive integer, meaning >0`
- **Default**: `1`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.freshnessChecks.*.name`

find -name glob the file must match; name the finished output so a half-written temp file never counts.

- **Type**: `string`
- **Default**: `"*"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.freshnessChecks.*.path`

Directory searched for the file.

- **Type**: `string`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.healthchecksPingUrlSecret`

Optional sops secret key holding a Healthchecks.io ping URL; each run pings /start, then success or /fail.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"healthchecks-gdrive-ping-url"`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.initialize`

Create the repository if `restic cat config` fails. Leave off once the repository exists:
a run that cannot see it (wrong OAuth client, a renamed folder) would otherwise start a
new empty repository and keep succeeding. Initialise by hand instead (docs/src/content/docs/guides/backups-and-recovery.md).

- **Type**: `boolean`
- **Default**: `false`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.metricsDir`

Node-exporter textfile directory for restic_backup_configured, restic_last_success_timestamp_seconds
and restic_snapshots_total. Null on hosts without a node exporter; use healthchecksPingUrlSecret there.

- **Type**: `null or absolute path`
- **Default**: `"/var/lib/prometheus-node-exporter-text"`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.packSizeMiB`

Restic target pack size in MiB (128 MiB avoids Google Drive's ~2 files/sec creation limit).

- **Type**: `positive integer, meaning >0`
- **Default**: `128`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.passwordSecret`

sops secret key containing the Restic repository password.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"restic-gdrive-password"`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.paths`

Filesystem paths to back up to Google Drive.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.pruneOpts`

Retention arguments passed to `restic forget --prune`.

- **Type**: `list of string`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

**Default:**

```nix
[
  "--keep-daily 7"
  "--keep-weekly 4"
  "--keep-monthly 12"
]
```

#### `my.backup.googleDrive.rcloneConfigSecret`

sops secret key containing a per-machine `drive.file`-scoped OAuth rclone.conf.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"rclone-gdrive-conf"`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.remoteName`

rclone remote name configured inside rcloneConfigSecret.

- **Type**: `string`
- **Default**: `"gdrive"`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.remotePath`

Folder path inside the Google Drive remote for this machine's Restic repository.

- **Type**: `string`
- **Default**: `"restic-backups/${config.networking.hostName}"`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.startHour`

Local hour of day (0-23) when the daily Google Drive backup triggers.

- **Type**: `integer between 0 and 23 (both inclusive)`
- **Default**: `4`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.tpsLimit`

rclone transactions-per-second limit against the Google Drive API.

- **Type**: `positive integer, meaning >0`
- **Default**: `8`
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

#### `my.backup.googleDrive.zfsSnapshot.datasets`

ZFS datasets (name to mountpoint) to snapshot atomically before each run. Backup paths
under these mountpoints are read from the snapshot, bound read-only over their live path,
so every file is captured at the same instant. The snapshot is destroyed after the run.

- **Type**: `attribute set of string`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/backup/restic-gdrive.nix`

**Example:**

```nix
{
  "rpool/tank" = "/tank";
  "rpool/var" = "/var";
}
```

#### `my.backup.sqliteBackupDir`

Root-only directory holding consistent SQLite snapshots.

- **Type**: `absolute path`
- **Default**: `"/var/backups/sqlite"`
- **Declared in**: `modules/services/backup/sqlite-snapshot.nix`

#### `my.backup.sqliteDatabases`

Mapping of logical database names to live SQLite database file paths to snapshot online before backups.
Each service module adds its own database here when the service is enabled.

- **Type**: `attribute set of string`
- **Default**: `{ }`
- **Declared in**: `modules/services/backup/sqlite-snapshot.nix`

**Example:**

```nix
{
  gitea = "/var/lib/gitea/data/gitea.db";
  grafana = "/var/lib/grafana/data/grafana.db";
  headscale = "/var/lib/headscale/db.sqlite";
  vaultwarden = "/var/lib/vaultwarden/db.sqlite3";
}
```

#### `my.backup.sqliteSnapshotTimeout`

Upper bound on each database's snapshot, as a coreutils `timeout` duration.

- **Type**: `string`
- **Default**: `"15m"`
- **Declared in**: `modules/services/backup/sqlite-snapshot.nix`

## Homelab Services

### `my.audiobookshelf`

#### `my.audiobookshelf.address`

Address for Audiobookshelf to bind to.

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/audiobookshelf.nix`

#### `my.audiobookshelf.dataDir`

Data directory name inside /var/lib for config and metadata.

- **Type**: `string`
- **Default**: `"audiobookshelf"`
- **Platform**: NixOS
- **Declared in**: `modules/services/audiobookshelf.nix`

#### `my.audiobookshelf.mediaDirectories`

Media directories Audiobookshelf needs access to (configured as libraries in the web UI).

- **Type**: `list of absolute path`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/audiobookshelf.nix`

**Example:**

```nix
[
  "/tank/media/audiobooks"
  "/tank/media/podcasts"
]
```

#### `my.audiobookshelf.openFirewall`

Whether to open the firewall for Audiobookshelf.

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/audiobookshelf.nix`

#### `my.audiobookshelf.port`

Port for Audiobookshelf web interface.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `8000`
- **Platform**: NixOS
- **Declared in**: `modules/services/audiobookshelf.nix`

### `my.cloudflareAccess`

#### `my.cloudflareAccess.configFile`

Path to the sync config JSON (`{ "apps": [ ... ] }`), loaded via LoadCredential.

- **Type**: `absolute path`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-access.nix`

#### `my.cloudflareAccess.enable`

Whether to enable Declarative Cloudflare Access sync.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-access.nix`

#### `my.cloudflareAccess.environmentFile`

Env file with CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID. Defaults to my.cloudflare.envFile.

- **Type**: `null or absolute path`
- **Default**: `config.my.cloudflare.envFile`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-access.nix`

#### `my.cloudflareAccess.interval`

How often to reconcile Access apps (systemd timer interval).

- **Type**: `string`
- **Default**: `"12h"`
- **Platform**: NixOS
- **Declared in**: `modules/services/cloudflare-access.nix`

### `my.docuseal`

#### `my.docuseal.address`

Address for DocuSeal to bind to.

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/docuseal.nix`

#### `my.docuseal.openFirewall`

Whether to open the firewall for DocuSeal.

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/docuseal.nix`

#### `my.docuseal.port`

Port for the DocuSeal web interface.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `3000`
- **Platform**: NixOS
- **Declared in**: `modules/services/docuseal.nix`

#### `my.docuseal.secretKeyBaseFile`

Path to a file containing the Rails secret key base
(generate with `openssl rand -hex 64`). Delivered to the
DynamicUser service via systemd LoadCredential, so a
root-owned sops secret works as-is.

- **Type**: `absolute path`
- **Platform**: NixOS
- **Declared in**: `modules/services/docuseal.nix`

### `my.gitPages`

#### `my.gitPages.address`

Loopback address git-pages binds to.

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.auditCollect`

Record site publication and deletion events in git-pages's audit log.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.authorization`

Forge authorization backend for wildcard archive uploads.

- **Type**: `one of "gitea", "forgejo", "gogs"`
- **Default**: `"gitea"`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.caddyPort`

Loopback port for Caddy on_demand_tls checks (null disables it; unneeded with wildcard certs).

- **Type**: `null or 16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.domain`

Host served in single-owner mode (owner != null), or base domain for wildcard mode (*.&lt;domain&gt;).

- **Type**: `string`
- **Default**: `""`
- **Example**: `"pages.example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.enable`

Whether to enable git-pages static site server.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.forgeUrl`

Base URL of the git forge used for clone templates and token authorization.

- **Type**: `string`
- **Default**: `""`
- **Example**: `"https://gitea.example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.indexRepo`

Repository name (or template) mapped to the root index site.

- **Type**: `string`
- **Default**: `"pages"`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.indexRepoBranch`

Branch served from the index repository on webhook updates.

- **Type**: `string`
- **Default**: `"pages"`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.maxManifestSize`

Maximum serialized site manifest size (Rustdoc workspaces easily exceed git-pages's 1MB default).

- **Type**: `string`
- **Default**: `"8MB"`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.maxSiteSize`

Maximum size of a published site or uploaded archive.

- **Type**: `string`
- **Default**: `"128MB"`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.memoryMax`

Systemd cgroup MemoryMax limit (git-pages derives GOMEMLIMIT from cgroup limits).

- **Type**: `string`
- **Default**: `"512M"`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.metricsPort`

Loopback port for Prometheus /metrics (null disables the listener).

- **Type**: `null or 16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `3022`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.owner`

Pin `domain` to one forge owner (`https://<domain>/<repo>/`); null serves multi-owner wildcards (`https://<owner>.<domain>/<repo>/`).

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"alice"`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

#### `my.gitPages.port`

HTTP port for serving and publishing pages (fronted by Caddy).

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `3020`
- **Platform**: NixOS
- **Declared in**: `modules/services/git-pages.nix`

### `my.gitea`

#### `my.gitea.actions.artifactRetentionDays`

Days to retain Gitea Actions artifacts before automatic cleanup.

- **Type**: `positive integer, meaning >0`
- **Default**: `14`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.actions.logRetentionDays`

Days to retain Gitea Actions run logs before automatic cleanup.

- **Type**: `positive integer, meaning >0`
- **Default**: `30`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.actions.zombieTaskTimeout`

Timeout after which unresponsive running Gitea Actions tasks are marked zombie.

- **Type**: `string`
- **Default**: `"10m"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.address`

Address Gitea binds to.

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.admin`

Declarative initial admin user. Created on first boot via `gitea admin user create`.
On subsequent boots the password is reset to match the file (idempotent), so rotating
the sops secret reprovisions the admin.

- **Type**: `null or (submodule)`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.admin.email`

Email for the initial admin account.

- **Type**: `string`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.admin.passwordFile`

Path to file containing the admin password (sops-managed).

- **Type**: `absolute path`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.admin.username`

Username for the initial admin account.

- **Type**: `string`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.domain`

Public domain name for Gitea (used for ROOT_URL and SSH clone URLs).

- **Type**: `string`
- **Example**: `"gitea.example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.enable`

Whether to enable Gitea self-hosted git service.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.mail.enable`

Whether to enable outbound mail (relayed via localhost:25).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.mail.from`

Sender email address.

- **Type**: `string`
- **Example**: `"gitea@example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.mail.fromName`

Sender display name.

- **Type**: `string`
- **Default**: `"Gitea"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.port`

HTTP port for Gitea to listen on (loopback only — Caddy fronts TLS).

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `3001`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.requireSigninView`

Require users to sign in before viewing any Gitea pages or repositories.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.sshPort`

Port advertised in SSH clone URLs. Defaults to the system sshd port.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `22`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.stateDir`

State directory for Gitea (also home of the system SSH user).

- **Type**: `string`
- **Default**: `"/var/lib/gitea"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.user`

System user/group Gitea runs as. Doubles as the SSH login (git@host).

- **Type**: `string`
- **Default**: `"git"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.webhook.allowedHostList`

Hosts or IPs Gitea webhooks are permitted to deliver to (security.ALLOWED_HOST_LIST).

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.webhook.egressMode`

Gitea egress policy when security.ALLOWED_HOST_LIST is set (lax restricts private hosts to the allowlist; strict restricts all hosts).

- **Type**: `one of "lax", "strict"`
- **Default**: `"lax"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.webhookBridge.debounceSeconds`

Seconds to wait for additional events before flushing a coalesced batch.

- **Type**: `positive integer, meaning >0`
- **Default**: `8`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.webhookBridge.enable`

Whether to enable loopback Gitea webhook filtering and coalescing bridge for Hermes.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.webhookBridge.listenPort`

Loopback HTTP port where hermes-gitea-bridge listens.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `9098`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.webhookBridge.maxWaitSeconds`

Maximum seconds to buffer events under continuous activity.

- **Type**: `positive integer, meaning >0`
- **Default**: `20`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.webhookBridge.minIntervalSeconds`

Minimum seconds between consecutive coalesced webhook dispatches.

- **Type**: `positive integer, meaning >0`
- **Default**: `45`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.webhookBridge.secretSecret`

SOPS secret name holding the shared Gitea webhook HMAC secret.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

#### `my.gitea.webhookBridge.targetUrl`

Hermes webhook URL receiving coalesced HMAC-V2 signed Gitea batches.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea.nix`

### `my.giteaRunner`

#### `my.giteaRunner.androidSdkDir`

Optional shared read-only Android SDK root exported via ANDROID_HOME and ANDROID_SDK_ROOT.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.cachePrune.actcacheMaxSizeGiB`

High-water mark in GiB for runner actcache LRU pruning.

- **Type**: `positive integer, meaning >0`
- **Default**: `20`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.cachePrune.derivedDataMaxAgeDays`

Remove runner Xcode DerivedData directories untouched for this many days.

- **Type**: `positive integer, meaning >0`
- **Default**: `2`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.cachePrune.enable`

Periodic prune of actcache, stale Xcode DerivedData, and idle or orphaned simulators.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.cachePrune.simulatorMaxDeviceGiB`

Erase idle runner CoreSimulator devices larger than this many GiB.

- **Type**: `positive integer, meaning >0`
- **Default**: `2`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.capacity`

Maximum number of concurrent jobs the runner will execute.

- **Type**: `positive integer, meaning >0`
- **Default**: `1`
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.containerMounts`

Pluggable persistent host-to-container bind mounts added by external or host modules.

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.containerMounts.*.containerPath`

Mount target path inside Docker CI job containers.

- **Type**: `string`
- **Example**: `"/cache/ci-corpus"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.containerMounts.*.hostPath`

Host directory created via tmpfiles and allowlisted in valid_volumes.

- **Type**: `string`
- **Example**: `"/var/cache/ci-corpus"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.containerMounts.*.mode`

Directory permission mode for the host mount path.

- **Type**: `string`
- **Default**: `"0777"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.containerOptions`

Extra Docker CLI options passed when launching job containers.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"--device /dev/kvm --volume /var/cache/ci:/cache/ci"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.containerPrivileged`

Whether to enable privileged mode for Docker job containers (needed for --device /dev/kvm).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.developerGroup`

Add the runner user to Apple's _developer group for xcodebuild test and lldb.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.dockerAutoPrune.dates`

Systemd OnCalendar schedule for Docker auto-pruning.

- **Type**: `string`
- **Default**: `"daily"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.dockerAutoPrune.enable`

Automatically prune unused CI Docker images, containers, and layers.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.dockerAutoPrune.maxAgeHours`

Keep Docker images and containers used within this many hours warm.

- **Type**: `positive integer, meaning >0`
- **Default**: `168`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.enable`

Whether to enable Gitea Actions runner.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.envs`

Extra environment variables injected into every job.

- **Type**: `attribute set of string`
- **Default**: `{ }`
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.extraPackages`

Extra Nix packages exposed on the runner's PATH.

- **Type**: `list of package`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.extraPathDirs`

Additional binary directories appended to the runner PATH (e.g. /opt/homebrew/bin).

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.gid`

GID for the dedicated runner group.

- **Type**: `signed integer`
- **Default**: `503`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.group`

Dedicated macOS group for the Gitea runner user (isolated from staff/admin).

- **Type**: `string`
- **Default**: `"_gitea-runner"`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.labels`

Runner labels mapping `runs-on` values to an execution environment.
Changing them makes the runner re-register on next start.

- **Type**: `list of string`
- **Declared in**: `modules/services/gitea-runner.nix`

**Default:**

```nix
[
  "ubuntu-latest:docker://docker.gitea.com/runner-images:ubuntu-latest"
  "ubuntu-24.04:docker://docker.gitea.com/runner-images:ubuntu-24.04"
  "native:host"
]
```

#### `my.giteaRunner.sccacheWebdav.bindAddress`

Host bridge IP (for example docker0) bound by the sccache WebDAV server.

- **Type**: `string`
- **Default**: `"172.17.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.sccacheWebdav.cacheDirName`

Subdirectory under /var/cache/ managed by systemd CacheDirectory.

- **Type**: `string`
- **Default**: `"ci-sccache"`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.sccacheWebdav.enable`

Whether to enable local WebDAV server for shared sccache across concurrent Docker CI jobs.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.sccacheWebdav.maxSizeGiB`

High-water mark in GiB that triggers daily sccache pruning.

- **Type**: `positive integer, meaning >0`
- **Default**: `30`
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.sccacheWebdav.port`

TCP port for the local sccache WebDAV server.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `4227`
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.sccacheWebdav.targetSizeGiB`

Low-water mark in GiB pruned down to once maxSizeGiB is exceeded.

- **Type**: `positive integer, meaning >0`
- **Default**: `25`
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.stateDir`

Private 0700 home, workdir, and cache root for the runner user. Uses the canonical /private/var path so git includeIf.gitdir rules written by actions/checkout match realpath on macOS.

- **Type**: `string`
- **Default**: `"/private/var/lib/gitea-runner"`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.tokenSecret`

sops key holding the runner registration token.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"gitea-runner-token"`
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.uid`

UID for the hidden runner account (&gt;= 501 for a standard user/&lt;uid&gt; launchd domain).

- **Type**: `signed integer`
- **Default**: `503`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.url`

Base URL of the Gitea instance the runner registers with.

- **Type**: `string`
- **Example**: `"https://gitea.example.com"`
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.user`

Dedicated isolated macOS user running Gitea Actions jobs.

- **Type**: `string`
- **Default**: `"_gitea-runner"`
- **Platform**: Darwin
- **Declared in**: `modules/services/gitea-runner.nix`

#### `my.giteaRunner.validVolumes`

Host paths or volume globs job containers are permitted to mount.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/gitea-runner.nix`

**Example:**

```nix
[
  "/var/cache/ci"
]
```

### `my.hermesCoordinator`

#### `my.hermesCoordinator.androidSdkDir`

Optional shared read-only Android SDK root exported via ANDROID_HOME and ANDROID_SDK_ROOT.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.autoLockConsole`

Whether to enable locking the physical console on GUI login when Hermes owns /dev/console.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.colima.cpus`

CPU count for Hermes's isolated Colima VM.

- **Type**: `positive integer, meaning >0`
- **Default**: `4`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.colima.disk`

Disk size in GiB for Hermes's isolated Colima VM.

- **Type**: `positive integer, meaning >0`
- **Default**: `40`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.colima.enable`

Whether to enable isolated Colima Docker VM under the Hermes user (gvproxy user-mode networking).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.colima.memory`

Memory in GiB for Hermes's isolated Colima VM.

- **Type**: `positive integer, meaning >0`
- **Default**: `4`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.colima.profile`

Colima profile name for Hermes's isolated VM (kept separate from the stowed default profile).

- **Type**: `string matching the pattern [A-Za-z0-9._-]+`
- **Default**: `"hermes"`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.diskSweep.colimaPrune.enable`

Run a daily Docker/Colima prune of unused containers, images, and build cache when Colima is enabled.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.diskSweep.colimaPrune.maxAgeHours`

Minimum age in hours before unused Docker/Colima resources are pruned.

- **Type**: `positive integer, meaning >0`
- **Default**: `24`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.diskSweep.enable`

Run a periodic local `worker-disk-watch --sweep-only` background daemon without invoking an LLM.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.diskSweep.intervalSeconds`

Interval in seconds between background local disk sweep runs.

- **Type**: `positive integer, meaning >0`
- **Default**: `1800`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.enable`

Whether to enable the Hermes coding coordinator.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.extraAgentsMd`

Optional push/credential guidance appended to the generated AGENTS.md.

- **Type**: `strings concatenated with "\n"`
- **Default**: `""`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.extraEnv`

Additional environment variables exported to the Hermes gateway, CLI, and Rex agents.

- **Type**: `attribute set of string`
- **Default**: `{ }`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.extraPackages`

Extra Nix packages exposed on the Hermes user's PATH.

- **Type**: `list of package`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.extraPathDirs`

Additional binary directories appended to the Hermes PATH (e.g. /opt/homebrew/bin).

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.extraPythonPackages`

Function from Hermes's Python package set to extra packages added to PYTHONPATH.

- **Type**: `function that evaluates to a(n) list of package`
- **Default**: `_: [ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.gid`

GID for the dedicated Hermes group.

- **Type**: `signed integer`
- **Default**: `450`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.gitUserEmail`

Git user.email written to the coordinator account's .gitconfig.

- **Type**: `string`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.gitUserName`

Git user.name written to the coordinator account's .gitconfig.

- **Type**: `string`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.gitea.baseUrl`

Dedicated Gitea HTTPS origin reachable through egress confinement.

- **Type**: `string matching the pattern https://[^/ ]+`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

**Default:**

```nix
"https://${lib.my.homelab.giteaDev.domain}:${toString lib.my.homelab.giteaDev.port}"
```

#### `my.hermesCoordinator.gitea.criticTokenSecret`

Optional SOPS key for a scoped read/review Gitea PAT used exclusively by critic PR review submission.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.gitea.enable`

Whether to enable direct Gitea HTTPS authentication (git, tea, and API token file).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.gitea.rewriteFromUrl`

Optional standard Gitea HTTPS origin rewritten to baseUrl via git url.insteadOf.

- **Type**: `null or string matching the pattern https://[^/ ]+`
- **Default**: `"https://${lib.my.homelab.giteaDev.domain}"`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.gitea.sshHost`

Optional Gitea hostname rewritten from SSH remotes to baseUrl and registered as tea ssh_host.

- **Type**: `null or string`
- **Default**: `lib.my.homelab.giteaDev.domain`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.gitea.tokenSecret`

SOPS key holding the scoped Gitea personal access token.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.gitea.username`

Gitea username paired with the scoped personal access token.

- **Type**: `string matching the pattern [A-Za-z0-9._-]+`
- **Default**: `"hermes-bot"`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.github.defaultOwner`

Optional owner key used by gh when invoked outside a matching GitHub repository.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.github.enable`

Whether to enable direct owner-scoped GitHub HTTPS authentication (git and gh).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.github.owners`

Per-owner GitHub fine-grained PAT mapping (keyed by GitHub owner/org name).

- **Type**: `attribute set of (submodule)`
- **Default**: `{ }`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.github.owners.<name>.tokenSecret`

SOPS key holding the fine-grained GitHub PAT for this owner or org.

- **Type**: `string`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.github.username`

GitHub username paired with fine-grained personal access tokens.

- **Type**: `string matching the pattern [A-Za-z0-9._-]+`
- **Default**: `"pperanich"`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.group`

Dedicated macOS group for the Hermes coordinator (isolated from staff).

- **Type**: `string`
- **Default**: `"hermes"`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.guiUser`

Whether to enable backing Hermes with an interactive macOS GUI account (created via sysadminctl).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.homeManager.enable`

Whether to enable managing the Hermes user's stowed dotfiles, zsh shell, dev tools, and AI CLI tools via Home Manager (`home-profiles/hermes`).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.honcho.enable`

Whether to enable wiring a workspace-scoped Honcho bearer JWT into Hermes gateway and CLI.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.honcho.jwtSecret`

SOPS key holding the workspace-scoped Honcho bearer JWT.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.logMaxMiB`

Maximum size in MiB for Hermes daemon logs before daily in-place trimming.

- **Type**: `positive integer, meaning >0`
- **Default**: `50`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.model`

Model ID for the ChatGPT subscription.

- **Type**: `string`
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.operatorUsers`

Local macOS users allowed to invoke hermes-ctl as the Hermes service user without a sudo password.

- **Type**: `list of string matching the pattern [a-z_][a-z0-9_-]*`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.passwordHashSecret`

SOPS key for the Hermes scrypt password verifier.

- **Type**: `string`
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.pf.allowedDnsServers`

DNS server IPs the Hermes user may query on port 53.

- **Type**: `list of string`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

**Default:**

```nix
[
  "100.100.100.100"
]
```

#### `my.hermesCoordinator.pf.allowedTcpEndpoints`

Explicit private/tailnet TCP endpoints the Hermes user may reach.

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.pf.allowedTcpEndpoints.*.address`

Allowed private/tailnet destination IP address.

- **Type**: `string`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.pf.allowedTcpEndpoints.*.port`

Allowed destination TCP port.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.pf.enable`

Enforce macOS pf per-UID outbound egress confinement for the Hermes user.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.plugins`

Declarative Hermes plugins linked under ~/.hermes/plugins/&lt;name&gt;.

- **Type**: `attribute set of absolute path`
- **Default**: `{ }`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.port`

Loopback HTTP port of the Hermes Webapp.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `9480`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.profileScripts`

Per-profile executable scripts copied as regular files into ~/.hermes/profiles/&lt;profile&gt;/scripts/&lt;name&gt;.

- **Type**: `attribute set of attribute set of absolute path`
- **Default**: `{ }`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.publicUrl`

Private HTTPS origin served by Caddy.

- **Type**: `string matching the pattern https://[^/ ]+`
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.qmd.collections`

Markdown collections managed and refreshed by the QMD timer.

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.qmd.collections.*.context`

Optional collection description passed to qmd context add.

- **Type**: `string`
- **Default**: `""`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.qmd.collections.*.name`

QMD collection name.

- **Type**: `string matching the pattern [A-Za-z0-9._-]+`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.qmd.collections.*.path`

Absolute directory path indexed by this QMD collection.

- **Type**: `string`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.qmd.enable`

Whether to enable running a warm QMD HTTP MCP daemon under the Hermes user.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.qmd.package`

QMD package providing the local hybrid Markdown search MCP server.

- **Type**: `package`
- **Default**: `<derivation qmd-2.9.0>`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.qmd.port`

Loopback HTTP port for the QMD MCP server.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `8181`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.qmd.refreshIntervalSeconds`

Interval in seconds between scheduled QMD collection update and embed runs.

- **Type**: `positive integer, meaning >0`
- **Default**: `900`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.repoSync.checkouts`

Absolute paths of Git checkouts to keep fast-forwarded to `origin/main`, because Hermes starts each Kanban worktree from the checkout's current commit.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.repoSync.intervalSeconds`

Interval in seconds between checkout sync runs.

- **Type**: `positive integer, meaning >0`
- **Default**: `300`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.rex.enable`

Run a persistent Rex server under the Hermes user for local coding sessions.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.rex.logLevel`

Minimum log level passed to `rex server run`.

- **Type**: `one of "debug", "info", "warn", "error"`
- **Default**: `"warn"`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.rex.logMaxSize`

Passed to `rex server run --log-max-size`; null disables Rex's self-truncation.

- **Type**: `null or string`
- **Default**: `"50MiB"`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.rex.tailnetPort`

Optional tailnet TCP port for remote attach via Tailscale WhoIs (admits peers permitted by Headscale ACLs).

- **Type**: `null or 16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.scripts`

Executable scripts copied as regular files into ~/.hermes/scripts/&lt;name&gt;.

- **Type**: `attribute set of absolute path`
- **Default**: `{ }`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.signingKeySecret`

SOPS key for signing Webapp sessions.

- **Type**: `string`
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.stateDir`

Private 0700 home and state directory for the Hermes user.

- **Type**: `string`
- **Default**: `"/var/lib/hermes"`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.uid`

UID for the dedicated Hermes user (use &gt;= 502 when guiUser is enabled).

- **Type**: `signed integer`
- **Default**: `450`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.user`

Dedicated macOS user running the Hermes coordinator.

- **Type**: `string`
- **Default**: `"hermes"`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.username`

Webapp login name.

- **Type**: `string matching the pattern [A-Za-z0-9._-]+`
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.webhook.enable`

Whether to enable Hermes loopback webhook receiver.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.webhook.host`

Bind host for the Hermes webhook HTTP listener.

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.webhook.port`

Loopback HTTP port for the Hermes webhook listener.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `8644`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.webhook.rateLimit`

Maximum webhook requests per minute per route.

- **Type**: `positive integer, meaning >0`
- **Default**: `30`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.workerEndpoint`

Rex login-server address including the worker account.

- **Type**: `string`
- **Declared in**: `modules/services/hermes-coordinator.nix`

#### `my.hermesCoordinator.writableConfig`

Whether to enable allowing the Hermes WebUI and CLI to persist config.yaml changes while keeping infrastructure and security settings locked in /etc/hermes/config.yaml.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-coordinator.nix`

### `my.hermesHostProbes`

#### `my.hermesHostProbes.backupAudit.alwaysSend`

Send a weekly all-clear webhook even when all checks pass (dead-man proof).

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.backupAudit.diskPaths`

Mount paths checked for disk headroom during backup audits.

- **Type**: `list of string`
- **Declared in**: `modules/services/hermes-host-probes.nix`

**Default:**

```nix
[
  "/"
]
```

#### `my.hermesHostProbes.backupAudit.enable`

Whether to enable scheduled backup freshness and disk audit pushing signed webhooks to Hermes.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.backupAudit.freshGlobs`

Backup dump globs (`dir:pattern:max_hours`) checked for non-empty freshness.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/services/hermes-host-probes.nix`

**Example:**

```nix
[
  "/tank/backups/postgres:all.sql.*:26"
]
```

#### `my.hermesHostProbes.backupAudit.hostLabel`

Host label reported in backup audit webhook payloads.

- **Type**: `string`
- **Default**: `"docs-eval"`
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.backupAudit.maxUnitAgeHours`

Maximum allowed age in hours since each backup unit last exited cleanly.

- **Type**: `positive integer, meaning >0`
- **Default**: `30`
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.backupAudit.onCalendar`

Systemd OnCalendar schedule for weekly backup freshness audits.

- **Type**: `string`
- **Default**: `"Sun *-*-* 08:00:00"`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.backupAudit.secretSecret`

SOPS secret key holding the shared HMAC webhook secret.

- **Type**: `null or string`
- **Default**: `null`
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.backupAudit.startHour`

Local hour of day for the weekly backup audit LaunchDaemon.

- **Type**: `integer between 0 and 23 (both inclusive)`
- **Default**: `8`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.backupAudit.startMinute`

Minute of hour for the weekly backup audit LaunchDaemon.

- **Type**: `integer between 0 and 59 (both inclusive)`
- **Default**: `30`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.backupAudit.startWeekday`

Weekday (0=Sunday) for the weekly backup audit LaunchDaemon.

- **Type**: `integer between 0 and 7 (both inclusive)`
- **Default**: `0`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.backupAudit.statusFiles`

Backup status file specs (`path:max_hours`) checked for exit_code=0 and freshness.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.backupAudit.targetUrl`

Hermes webhook URL receiving signed backup audit payloads.

- **Type**: `null or string`
- **Default**: `null`
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.backupAudit.units`

Backup systemd service units checked for recent success.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.alwaysSend`

Send a verification webhook even when all post-reboot checks pass.

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.delaySeconds`

Minimum host uptime seconds before running checks after a reboot.

- **Type**: `unsigned integer, meaning >=0`
- **Default**: `90`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.enable`

Whether to enable post-reboot launchd domain, service, and HTTP health verification webhook.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.hostLabel`

Host label reported in post-reboot verification webhook payloads.

- **Type**: `string`
- **Default**: `config.networking.hostName`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.httpUrls`

Local or proxy HTTP(S) endpoints checked for non-5xx reachability.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.launchdDomains`

Launchd domains (for example `gui/502`) that must be loaded.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.launchdServices`

Launchd service specs checked for running or clean exit state.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.outputFile`

Optional path where the latest JSON verification receipt is written.

- **Type**: `null or string`
- **Default**: `"/var/log/hermes-boot-verify.json"`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.retries`

Maximum verification attempts while slow services finish starting.

- **Type**: `positive integer, meaning >0`
- **Default**: `3`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.retryIntervalSeconds`

Seconds to wait between failing verification attempts.

- **Type**: `unsigned integer, meaning >=0`
- **Default**: `20`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.secretSecret`

SOPS secret key holding the shared HMAC webhook secret.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.bootVerify.targetUrl`

Hermes webhook URL receiving signed post-reboot verification payloads.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.glitchtipWatch.apiTokenSecret`

SOPS secret key holding a read-only GlitchTip Bearer API token.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.glitchtipWatch.enable`

Whether to enable scheduled local GlitchTip issue poller pushing signed webhooks to Hermes.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.glitchtipWatch.glitchtipUrl`

Loopback HTTP URL of the GlitchTip web container.

- **Type**: `string`
- **Default**: `"http://127.0.0.1:8180"`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.glitchtipWatch.heartbeatDays`

Days of quiet before sending a synthetic relay heartbeat (0 disables).

- **Type**: `unsigned integer, meaning >=0`
- **Default**: `30`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.glitchtipWatch.hostHeader`

Optional Host header sent to GlitchTip.

- **Type**: `string`
- **Default**: `""`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.glitchtipWatch.onCalendar`

Systemd OnCalendar schedule for GlitchTip issue polling.

- **Type**: `string`
- **Default**: `"*:0/10"`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.glitchtipWatch.orgSlug`

GlitchTip organization slug (empty auto-discovers the first accessible org).

- **Type**: `string`
- **Default**: `""`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.glitchtipWatch.secretSecret`

SOPS secret key holding the shared HMAC webhook secret.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-host-probes.nix`

#### `my.hermesHostProbes.glitchtipWatch.targetUrl`

Hermes webhook URL receiving signed GlitchTip issue alerts.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-host-probes.nix`

### `my.hermesWorker`

#### `my.hermesWorker.egressFirewall.allowedDnsServers`

Private DNS server IPs workers may query on UDP/TCP 53.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.egressFirewall.allowedTcpEndpoints`

Explicit private TCP endpoints workers may connect to.

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.egressFirewall.allowedTcpEndpoints.*.address`

Allowed private destination IPv4 or IPv6 address.

- **Type**: `string`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.egressFirewall.allowedTcpEndpoints.*.port`

Allowed destination TCP port.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.egressFirewall.blockedLoopbackPorts`

Loopback TCP ports blocked for worker UIDs (e.g. mirrored host admin ports).

- **Type**: `list of 16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.egressFirewall.enable`

Whether to enable per-UID nftables outbound private-network confinement for worker accounts.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.enable`

Whether to enable isolated Linux coding worker accounts for Hermes.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.extraEnv`

Extra environment variables exported into each worker account's shell profile.

- **Type**: `attribute set of string`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.extraPackages`

Extra Nix packages installed on PATH for each worker account.

- **Type**: `list of package`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.gitUserEmail`

Git user.email written to each worker account's .gitconfig.

- **Type**: `string`
- **Default**: `"pperanich@gmail.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.gitUserName`

Git user.name written to each worker account's .gitconfig.

- **Type**: `string`
- **Default**: `"Preston Peranich"`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.gitea.baseUrl`

Dedicated Gitea HTTPS origin reachable through egress confinement.

- **Type**: `string matching the pattern https://[^/ ]+`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

**Default:**

```nix
"https://${lib.my.homelab.giteaDev.domain}:${toString lib.my.homelab.giteaDev.port}"
```

#### `my.hermesWorker.gitea.enable`

Whether to enable direct Gitea HTTPS authentication (git, tea, and API token file).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.gitea.rewriteFromUrl`

Optional standard Gitea HTTPS origin rewritten to baseUrl via git url.insteadOf.

- **Type**: `null or string matching the pattern https://[^/ ]+`
- **Default**: `"https://${lib.my.homelab.giteaDev.domain}"`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.gitea.sshHost`

Optional Gitea hostname rewritten from SSH remotes to baseUrl and registered as tea ssh_host.

- **Type**: `null or string`
- **Default**: `lib.my.homelab.giteaDev.domain`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.gitea.tokenSecret`

SOPS key holding the scoped Gitea personal access token.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.gitea.username`

Gitea username paired with the scoped personal access token.

- **Type**: `string matching the pattern [A-Za-z0-9._-]+`
- **Default**: `"hermes-bot"`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.github.defaultOwner`

Optional owner key used by gh when invoked outside a matching GitHub repository.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.github.enable`

Whether to enable direct owner-scoped GitHub HTTPS authentication (git and gh).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.github.owners`

Per-owner GitHub fine-grained PAT mapping (keyed by GitHub owner/org name).

- **Type**: `attribute set of (submodule)`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.github.owners.<name>.tokenSecret`

SOPS key holding the fine-grained GitHub PAT for this owner or org.

- **Type**: `string`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.github.username`

GitHub username paired with fine-grained personal access tokens.

- **Type**: `string matching the pattern [A-Za-z0-9._-]+`
- **Default**: `"pperanich"`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.homeManager.enable`

Manage each worker account's stowed dotfiles, zsh shell, dev tools, and AI CLI tools via Home Manager (`home-profiles/hermes`).

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.principals`

Tailnet principals admitted by the Rex login server to each worker account.

- **Type**: `list of string`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

**Default:**

```nix
[
  "tailscale:tag:agent-host"
  "tailscale:tag:admin"
  "tailscale:tag:mobile"
]
```

#### `my.hermesWorker.users`

Dedicated unprivileged Linux worker account names.

- **Type**: `list of string matching the pattern [a-z_][a-z0-9_-]*`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

**Default:**

```nix
[
  "hermes"
]
```

#### `my.hermesWorker.wikiSync.enable`

Whether to enable periodic read-only filtered sparse-checkout sync of the Hermes wiki.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.wikiSync.excludePaths`

Wiki-relative paths excluded from the worker sparse-checkout and verified absent on disk.

- **Type**: `list of string`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

**Default:**

```nix
[
  "personal/"
  "sources/"
  "overview/homelab-topology.md"
]
```

#### `my.hermesWorker.wikiSync.interval`

Systemd timer OnUnitActiveSec interval between wiki sync runs.

- **Type**: `string`
- **Default**: `"15m"`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.wikiSync.repoUrl`

Git HTTPS URL of the wiki repository to sparse-checkout for each worker.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.wikiSync.targetSubdir`

Subdirectory under each worker's home directory receiving the filtered wiki checkout.

- **Type**: `string matching the pattern [A-Za-z0-9._-]+`
- **Default**: `"wiki"`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

#### `my.hermesWorker.wslConfinement`

Whether to enable WSL interop (/run/WSL) and Windows drive (/mnt) ACL denial for worker accounts.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/hermes-worker.nix`

### `my.homeAssistant`

#### `my.homeAssistant.address`

Address for the Home Assistant web interface to bind to

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/home-assistant.nix`

#### `my.homeAssistant.configDir`

Directory for Home Assistant configuration and state

- **Type**: `absolute path`
- **Default**: `"/var/lib/hass"`
- **Platform**: NixOS
- **Declared in**: `modules/services/home-assistant.nix`

#### `my.homeAssistant.extraComponents`

Additional Home Assistant components beyond the defaults

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/home-assistant.nix`

#### `my.homeAssistant.openFirewall`

Open the firewall for the Home Assistant web interface

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/home-assistant.nix`

#### `my.homeAssistant.port`

Port for the Home Assistant web interface

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `8123`
- **Platform**: NixOS
- **Declared in**: `modules/services/home-assistant.nix`

#### `my.homeAssistant.trustedProxies`

Reverse proxies allowed to set X-Forwarded-For

- **Type**: `list of string`
- **Platform**: NixOS
- **Declared in**: `modules/services/home-assistant.nix`

**Default:**

```nix
[
  "127.0.0.1"
  "::1"
]
```

**Example:**

```nix
[
  "127.0.0.1"
  "::1"
]
```

### `my.homepage`

#### `my.homepage.allowedHosts`

Hostname(s) passed to services.homepage-dashboard.allowedHosts.

- **Type**: `string`
- **Default**: `""`
- **Example**: `"home.example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.enable`

Whether to enable Homepage dashboard with pluggable service groups.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.favicon`

Favicon URL for the Homepage dashboard.

- **Type**: `string`
- **Default**: `"https://cdn.jsdelivr.net/gh/walkxcode/dashboard-icons/png/homepage.png"`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.groups`

Pluggable service groups merged across modules and ordered by group.order.

- **Type**: `attribute set of (submodule)`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.groups.<name>.columns`

Number of columns for row layout.

- **Type**: `positive integer, meaning >0`
- **Default**: `4`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.groups.<name>.order`

Sort order of this group relative to other groups (lower appears first).

- **Type**: `signed integer`
- **Default**: `100`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.groups.<name>.services`

Service entries rendered inside this group.

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.groups.<name>.services.*.description`

Short subtitle displayed beneath the service name.

- **Type**: `string`
- **Default**: `""`
- **Example**: `"Metrics, logs & alerts"`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.groups.<name>.services.*.href`

Full destination URL (mutually exclusive with sub).

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"https://app.example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.groups.<name>.services.*.icon`

Homepage icon identifier (dashboard-icons name, mdi-* icon, or HTTPS URL).

- **Type**: `string`
- **Example**: `"grafana"`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.groups.<name>.services.*.name`

Display name of the service tile.

- **Type**: `string`
- **Example**: `"Grafana"`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.groups.<name>.services.*.path`

Optional URL path appended when sub is used.

- **Type**: `string`
- **Default**: `""`
- **Example**: `"/admin"`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.groups.<name>.services.*.sub`

Subdomain under lib.my.homelab.publicDomain (mutually exclusive with href).

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"grafana"`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.groups.<name>.style`

Homepage layout style for this group.

- **Type**: `one of "row", "column"`
- **Default**: `"row"`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.headerStyle`

Homepage headerStyle setting.

- **Type**: `string`
- **Default**: `"clean"`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.title`

Browser page title for the Homepage dashboard.

- **Type**: `string`
- **Default**: `"Homelab"`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

#### `my.homepage.widgets`

Top-level Homepage widgets list.

- **Type**: `list of attribute set of anything`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/homepage.nix`

### `my.honcho`

#### `my.honcho.backupDir`

Host directory where nightly compressed Honcho pg_dump backups are written.

- **Type**: `string`
- **Default**: `"/var/backups/honcho"`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.colimaProfile`

Colima profile name whose Docker socket runs Honcho containers.

- **Type**: `string matching the pattern [A-Za-z0-9._-]+`
- **Default**: `"default"`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.enable`

Whether to enable self-hosted Honcho memory server via Colima Docker Compose.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.group`

macOS group owning Honcho SOPS env files and backup directory.

- **Type**: `string`
- **Default**: `"staff"`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.homeDir`

Home directory containing .colima/&lt;profile&gt;/docker.sock and colima-shared.

- **Type**: `string`
- **Default**: `"/var/lib/honcho"`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.image`

OCI image for Honcho API and deriver containers.

- **Type**: `string`
- **Default**: `"ghcr.io/plastic-labs/honcho:v3.8.0"`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.jwtSecret`

SOPS key holding Honcho's AUTH_JWT_SECRET signing secret.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.openaiApiKeySecret`

SOPS key holding the OpenAI API key for Honcho LLMs and 1536-dim embeddings.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.port`

Loopback HTTP port for the Honcho API server.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `8000`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.postgresImage`

OCI image for Honcho PostgreSQL with pgvector.

- **Type**: `string`
- **Default**: `"pgvector/pgvector:pg15"`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.postgresPasswordSecret`

SOPS key holding the internal Honcho PostgreSQL password.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.redisImage`

OCI image for Honcho Redis cache.

- **Type**: `string`
- **Default**: `"redis:8.2"`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

#### `my.honcho.user`

macOS user owning the target Colima profile and Honcho compose stack.

- **Type**: `string`
- **Default**: `"honcho"`
- **Platform**: Darwin
- **Declared in**: `modules/services/honcho.nix`

### `my.immich`

#### `my.immich.address`

Address for Immich to bind to

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/immich.nix`

#### `my.immich.enableHardwareTranscoding`

Enable hardware-accelerated video transcoding (requires compatible GPU)

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/immich.nix`

#### `my.immich.enableMachineLearning`

Enable ML features (smart search, face detection). Pulls in PyTorch (~2GB).

- **Type**: `boolean`
- **Default**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/immich.nix`

#### `my.immich.mediaLocation`

Directory for Immich media storage

- **Type**: `absolute path`
- **Default**: `"/tank/appdata/immich"`
- **Platform**: NixOS
- **Declared in**: `modules/services/immich.nix`

#### `my.immich.openFirewall`

Whether to open the firewall for Immich

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/immich.nix`

#### `my.immich.port`

Port for Immich web interface

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `2283`
- **Platform**: NixOS
- **Declared in**: `modules/services/immich.nix`

### `my.jellyfin`

#### `my.jellyfin.cacheDir`

Directory for Jellyfin transcoding cache.

- **Type**: `absolute path`
- **Default**: `"/var/cache/jellyfin"`
- **Platform**: NixOS
- **Declared in**: `modules/services/jellyfin.nix`

#### `my.jellyfin.dataDir`

Base data directory for Jellyfin metadata and configuration.

- **Type**: `absolute path`
- **Default**: `"/var/lib/jellyfin"`
- **Platform**: NixOS
- **Declared in**: `modules/services/jellyfin.nix`

#### `my.jellyfin.enableHardwareAcceleration`

Enable hardware-accelerated video transcoding (requires compatible GPU).

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/jellyfin.nix`

#### `my.jellyfin.hardwareAccelerationType`

Hardware acceleration method. VAAPI works with most Intel/AMD GPUs.

- **Type**: `one of "vaapi", "qsv", "nvenc", "v4l2m2m", "rkmpp"`
- **Default**: `"vaapi"`
- **Platform**: NixOS
- **Declared in**: `modules/services/jellyfin.nix`

#### `my.jellyfin.hardwareDevice`

Path to the GPU render device for hardware transcoding.

- **Type**: `null or absolute path`
- **Default**: `"/dev/dri/renderD128"`
- **Platform**: NixOS
- **Declared in**: `modules/services/jellyfin.nix`

#### `my.jellyfin.mediaDirectories`

Media directories the Jellyfin user needs read access to.

- **Type**: `list of absolute path`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/jellyfin.nix`

**Example:**

```nix
[
  "/tank/media/movies"
  "/tank/media/tv"
  "/tank/media/music"
]
```

#### `my.jellyfin.openFirewall`

Whether to open the firewall for Jellyfin (HTTP 8096, HTTPS 8920, discovery 1900/7359).

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/jellyfin.nix`

### `my.navidrome`

#### `my.navidrome.address`

Address for Navidrome to bind to.

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/navidrome.nix`

#### `my.navidrome.environmentFile`

Environment file for secret ND_* variables (e.g., Spotify, Last.fm keys).

- **Type**: `null or absolute path`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/navidrome.nix`

#### `my.navidrome.extraSettings`

Additional Navidrome settings merged into the config. See https://www.navidrome.org/docs/usage/configuration-options/

- **Type**: `attribute set`
- **Default**: `{ }`
- **Platform**: NixOS
- **Declared in**: `modules/services/navidrome.nix`

**Example:**

```nix
{
  ScanSchedule = "@every 1h";
  TranscodingCacheSize = "512MB";
}
```

#### `my.navidrome.musicFolder`

Path to the music library directory.

- **Type**: `absolute path`
- **Example**: `"/tank/media/music"`
- **Platform**: NixOS
- **Declared in**: `modules/services/navidrome.nix`

#### `my.navidrome.openFirewall`

Whether to open the firewall for Navidrome.

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/navidrome.nix`

#### `my.navidrome.port`

Port for Navidrome web interface.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `4533`
- **Platform**: NixOS
- **Declared in**: `modules/services/navidrome.nix`

### `my.nextcloud`

#### `my.nextcloud.datadir`

Directory for Nextcloud data storage.

- **Type**: `absolute path`
- **Default**: `"/var/lib/nextcloud"`
- **Platform**: NixOS
- **Declared in**: `modules/services/nextcloud.nix`

#### `my.nextcloud.defaultPhoneRegion`

Default phone region (ISO 3166-1 alpha-2).

- **Type**: `string`
- **Default**: `"US"`
- **Platform**: NixOS
- **Declared in**: `modules/services/nextcloud.nix`

#### `my.nextcloud.extraApps`

Nextcloud apps to install from nixpkgs (by attribute name).

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/nextcloud.nix`

**Example:**

```nix
[
  "calendar"
  "contacts"
  "tasks"
  "notes"
]
```

#### `my.nextcloud.extraTrustedDomains`

Additional trusted domains beyond hostName.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/nextcloud.nix`

**Example:**

```nix
[
  "192.168.0.161"
]
```

#### `my.nextcloud.hostName`

FQDN for the Nextcloud instance.

- **Type**: `string`
- **Example**: `"nextcloud.prestonperanich.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/nextcloud.nix`

#### `my.nextcloud.listenAddress`

Address for the local Nginx backend to bind to.

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/nextcloud.nix`

#### `my.nextcloud.listenPort`

Port for the local Nginx backend to listen on.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `8088`
- **Platform**: NixOS
- **Declared in**: `modules/services/nextcloud.nix`

#### `my.nextcloud.maxUploadSize`

Maximum upload size.

- **Type**: `string`
- **Default**: `"16G"`
- **Platform**: NixOS
- **Declared in**: `modules/services/nextcloud.nix`

#### `my.nextcloud.openFirewall`

Whether to open listenPort in the host firewall.

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/nextcloud.nix`

#### `my.nextcloud.trustedProxies`

Reverse proxy IPs to trust for X-Forwarded-For headers.

- **Type**: `list of string`
- **Platform**: NixOS
- **Declared in**: `modules/services/nextcloud.nix`

**Default:**

```nix
[
  "127.0.0.1"
  "::1"
]
```

**Example:**

```nix
[
  "127.0.0.1"
  "::1"
]
```

### `my.opencloud`

#### `my.opencloud.address`

Address for OpenCloud to bind to.

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/opencloud.nix`

#### `my.opencloud.adminPasswordSecret`

sops key holding the initial admin password. The module renders
IDM_ADMIN_PASSWORD from it, so the env var name stays in here.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"opencloud-admin-pass"`
- **Platform**: NixOS
- **Declared in**: `modules/services/opencloud.nix`

#### `my.opencloud.environmentFile`

Escape hatch for supplying IDM_ADMIN_PASSWORD yourself. Prefer
adminPasswordSecret, which builds this file from sops.

- **Type**: `null or absolute path`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/opencloud.nix`

#### `my.opencloud.openFirewall`

Whether to open the firewall for OpenCloud.

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/opencloud.nix`

#### `my.opencloud.port`

Port for OpenCloud proxy service.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `9200`
- **Platform**: NixOS
- **Declared in**: `modules/services/opencloud.nix`

#### `my.opencloud.stateDir`

Directory for OpenCloud data storage.

- **Type**: `absolute path`
- **Default**: `"/var/lib/opencloud"`
- **Platform**: NixOS
- **Declared in**: `modules/services/opencloud.nix`

#### `my.opencloud.url`

Public URL for the OpenCloud instance (including scheme).

- **Type**: `string`
- **Example**: `"https://opencloud.prestonperanich.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/opencloud.nix`

### `my.paperless`

#### `my.paperless.address`

Address for the paperless web server to listen on

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.consumptionDir`

Directory watched for new documents to ingest

- **Type**: `null or absolute path`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.dataDir`

Directory for paperless data (database, archive, thumbnails)

- **Type**: `absolute path`
- **Default**: `"/var/lib/paperless"`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.domain`

Public domain paperless is served under (sets PAPERLESS_URL for CSRF)

- **Type**: `string`
- **Example**: `"paperless.example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.openFirewall`

Open the firewall for the paperless web server

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.passwordFile`

File containing the initial admin password

- **Type**: `null or absolute path`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.port`

Port for the paperless web server

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `28981`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.webhookDigest.apiTokenSecret`

SOPS secret key holding a read-only Paperless DRF API token.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.webhookDigest.enable`

Whether to enable scheduled signed webhook digest of newly added Paperless documents.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.webhookDigest.heartbeatDays`

Days of quiet before sending a synthetic relay heartbeat (0 disables).

- **Type**: `unsigned integer, meaning >=0`
- **Default**: `30`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.webhookDigest.onCalendar`

Systemd OnCalendar schedule for the daily Paperless digest.

- **Type**: `string`
- **Default**: `"*-*-* 19:00:00"`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.webhookDigest.secretSecret`

SOPS secret key holding the shared HMAC webhook secret.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

#### `my.paperless.webhookDigest.targetUrl`

Hermes webhook URL receiving newly scanned Paperless document digests.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/paperless.nix`

### `my.radicale`

#### `my.radicale.address`

Address for Radicale to bind to.

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/radicale.nix`

#### `my.radicale.basicAuthHashEnvVar`

Read-only. Name of the env var carrying the basic_auth hash.

- **Type**: `string`
- **Default**: `"RADICALE_PASSWORD_HASH"`
- **Read-only**: yes
- **Platform**: NixOS
- **Declared in**: `modules/services/radicale.nix`

#### `my.radicale.basicAuthHashPlaceholder`

Read-only. Caddy env-var reference for the hash, ready to drop into a
vhost: `pperanich ${config.my.radicale.basicAuthHashPlaceholder}`.
Built by concatenation because `{$${var}}` inside an indented string
is a literal-$ escape, not an interpolation.

- **Type**: `string`
- **Default**: `"{$RADICALE_PASSWORD_HASH}"`
- **Read-only**: yes
- **Platform**: NixOS
- **Declared in**: `modules/services/radicale.nix`

#### `my.radicale.basicAuthHashSecret`

sops key holding a bcrypt hash for Caddy's basic_auth. When set, the
module renders it into Caddy's EnvironmentFile; reference it in the
vhost via basicAuthHashPlaceholder.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"radicale-password-hash"`
- **Platform**: NixOS
- **Declared in**: `modules/services/radicale.nix`

#### `my.radicale.dataDir`

Directory for Radicale calendar/contact storage.

- **Type**: `absolute path`
- **Default**: `"/var/lib/radicale/collections"`
- **Platform**: NixOS
- **Declared in**: `modules/services/radicale.nix`

#### `my.radicale.port`

Port for Radicale to listen on.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `5232`
- **Platform**: NixOS
- **Declared in**: `modules/services/radicale.nix`

### `my.scanservjs`

#### `my.scanservjs.address`

Address for scanservjs to bind to

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/scanservjs.nix`

#### `my.scanservjs.basicAuthHashEnvVar`

Read-only. Name of the env var carrying the basic_auth hash.

- **Type**: `string`
- **Default**: `"SCANSERVJS_PASSWORD_HASH"`
- **Read-only**: yes
- **Platform**: NixOS
- **Declared in**: `modules/services/scanservjs.nix`

#### `my.scanservjs.basicAuthHashPlaceholder`

Read-only. Caddy env-var reference for the hash, ready to drop into a
vhost: `pperanich ${config.my.scanservjs.basicAuthHashPlaceholder}`.
Built by concatenation because `{$${var}}` inside an indented string
is a literal-$ escape, not an interpolation.

- **Type**: `string`
- **Default**: `"{$SCANSERVJS_PASSWORD_HASH}"`
- **Read-only**: yes
- **Platform**: NixOS
- **Declared in**: `modules/services/scanservjs.nix`

#### `my.scanservjs.basicAuthHashSecret`

sops key holding a bcrypt hash for Caddy's basic_auth. When set, the
module renders it into Caddy's EnvironmentFile; reference it in the
vhost via basicAuthHashPlaceholder.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"scanservjs-password-hash"`
- **Platform**: NixOS
- **Declared in**: `modules/services/scanservjs.nix`

#### `my.scanservjs.openFirewall`

Open the configured TCP port in the host firewall

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/scanservjs.nix`

#### `my.scanservjs.outputDir`

Directory where finished scans are written (must be writable by scanservjs user)

- **Type**: `absolute path`
- **Default**: `"/var/lib/scanservjs/data/output"`
- **Platform**: NixOS
- **Declared in**: `modules/services/scanservjs.nix`

#### `my.scanservjs.port`

Port for scanservjs web UI

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `8080`
- **Platform**: NixOS
- **Declared in**: `modules/services/scanservjs.nix`

#### `my.scanservjs.scanner.discovery`

Allow mDNS and WS-Discovery broadcast probing in addition to any pinned device

- **Type**: `boolean`
- **Default**: `false`
- **Platform**: NixOS
- **Declared in**: `modules/services/scanservjs.nix`

#### `my.scanservjs.scanner.name`

Friendly name for the pinned scanner (only used when scanner.url is set)

- **Type**: `string`
- **Default**: `"Network Scanner"`
- **Platform**: NixOS
- **Declared in**: `modules/services/scanservjs.nix`

#### `my.scanservjs.scanner.url`

Pin a specific eSCL/AirScan device URL. When null and discovery is
enabled, sane-airscan relies on mDNS discovery (requires Avahi reachability).

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"http://10.0.20.50/eSCL"`
- **Platform**: NixOS
- **Declared in**: `modules/services/scanservjs.nix`

### `my.stalwart`

#### `my.stalwart.enable`

Whether to enable Stalwart mail server for outbound transactional email via Resend.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

#### `my.stalwart.hostname`

FQDN of the mail server (used in SMTP EHLO)

- **Type**: `string`
- **Example**: `"mail.example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

#### `my.stalwart.listenAddress`

Address for the SMTP listener (localhost-only by default)

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

#### `my.stalwart.listenPort`

Port for the SMTP listener

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `25`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

#### `my.stalwart.relayCredentialFile`

Path to file containing the Resend API key (used as SMTP password)

- **Type**: `absolute path`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

#### `my.stalwart.webhookIngress.domain`

Recipient domain routed to the webhook bridge.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

#### `my.stalwart.webhookIngress.enable`

Whether to enable routing matching local recipient addresses to a signed webhook bridge.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

#### `my.stalwart.webhookIngress.listenAddresses`

Addresses where hermes-mail-bridge listens.

- **Type**: `list of string`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

**Default:**

```nix
[
  "127.0.0.1"
]
```

#### `my.stalwart.webhookIngress.listenPort`

SMTP port where the mail bridge listens.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `2525`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

#### `my.stalwart.webhookIngress.localPartPrefix`

Exact local-part or plus-address prefix routed to the webhook bridge.

- **Type**: `string`
- **Default**: `"hermes"`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

#### `my.stalwart.webhookIngress.relayHost`

Hostname Stalwart resolves for the local webhook bridge relay.

- **Type**: `string`
- **Default**: `"localhost"`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

#### `my.stalwart.webhookIngress.secretSecret`

SOPS key holding the HMAC V2 secret shared with the webhook receiver.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

#### `my.stalwart.webhookIngress.targetUrl`

Destination HTTPS webhook URL for the mail bridge.

- **Type**: `null or string`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/stalwart.nix`

### `my.vaultwarden`

#### `my.vaultwarden.address`

Address for Vaultwarden to bind to

- **Type**: `string`
- **Default**: `"127.0.0.1"`
- **Platform**: NixOS
- **Declared in**: `modules/services/vaultwarden.nix`

#### `my.vaultwarden.adminTokenFile`

Path to a file containing the plaintext admin token. Will be Argon2id-hashed at service start.

- **Type**: `null or absolute path`
- **Default**: `null`
- **Platform**: NixOS
- **Declared in**: `modules/services/vaultwarden.nix`

#### `my.vaultwarden.domain`

Domain name for Vaultwarden

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"vault.example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/vaultwarden.nix`

#### `my.vaultwarden.enable`

Whether to enable Vaultwarden password manager.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/vaultwarden.nix`

#### `my.vaultwarden.environmentFiles`

Environment files passed to the Vaultwarden systemd service (e.g. SMTP config, admin token)

- **Type**: `list of absolute path`
- **Default**: `[ ]`
- **Platform**: NixOS
- **Declared in**: `modules/services/vaultwarden.nix`

#### `my.vaultwarden.ipHeader`

Header containing the real client IP (set by reverse proxy)

- **Type**: `string`
- **Default**: `"X-Forwarded-For"`
- **Platform**: NixOS
- **Declared in**: `modules/services/vaultwarden.nix`

#### `my.vaultwarden.port`

Port for Vaultwarden to listen on

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `8222`
- **Platform**: NixOS
- **Declared in**: `modules/services/vaultwarden.nix`

#### `my.vaultwarden.smtpFrom`

Email address used as the sender for Vaultwarden emails

- **Type**: `string`
- **Example**: `"vaultwarden@example.com"`
- **Platform**: NixOS
- **Declared in**: `modules/services/vaultwarden.nix`

#### `my.vaultwarden.smtpFromName`

Display name for the sender

- **Type**: `string`
- **Default**: `"Vaultwarden"`
- **Platform**: NixOS
- **Declared in**: `modules/services/vaultwarden.nix`

### `my.webosDevmodeRenew`

#### `my.webosDevmodeRenew.enable`

Whether to enable periodic LG webOS Developer Mode session renewal.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Platform**: NixOS
- **Declared in**: `modules/services/webos-devmode-renew.nix`

#### `my.webosDevmodeRenew.interval`

systemd OnCalendar schedule for renewing the session.

- **Type**: `string`
- **Default**: `"weekly"`
- **Platform**: NixOS
- **Declared in**: `modules/services/webos-devmode-renew.nix`

#### `my.webosDevmodeRenew.minHours`

Fail the unit when remaining session hours drop below this threshold.

- **Type**: `unsigned integer, meaning >=0`
- **Default**: `100`
- **Platform**: NixOS
- **Declared in**: `modules/services/webos-devmode-renew.nix`

#### `my.webosDevmodeRenew.sessionTokenSecret`

sops key holding the TV's /var/luna/preferences/devmode_enabled token.

- **Type**: `null or string`
- **Default**: `null`
- **Example**: `"webos-devmode-token"`
- **Platform**: NixOS
- **Declared in**: `modules/services/webos-devmode-renew.nix`

#!/usr/bin/env python3
"""Render deterministic, MDX-safe Starlight reference docs from Nix JSON."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlparse

ROUTER_SUBMODULE_ORDER: list[tuple[str, str]] = [
    ("core.nix", "Core"),
    ("vlans.nix", "VLANs and Networks"),
    ("firewall.nix", "Firewall"),
    ("dhcp.nix", "DHCP"),
    ("dns.nix", "DNS"),
    ("ddns.nix", "Dynamic DNS"),
    ("blocky.nix", "Blocky"),
    ("sqm.nix", "Traffic Shaping (SQM)"),
    ("monitoring.nix", "Monitoring"),
    ("ids.nix", "Intrusion Detection (CrowdSec)"),
    ("mdns.nix", "mDNS"),
    ("ssdp-relay.nix", "SSDP Relay"),
    ("unifi.nix", "UniFi Controller"),
]

SERVICE_CATEGORIES: list[tuple[str, list[str]]] = [
    ("System, Workstations and User", ["desktop", "remoteDeploy", "pperanich", "rex", "colima", "wirelessClient"]),
    (
        "Tailnet, VPN and Cloudflare",
        [
            "tailscale",
            "headscale",
            "headplane",
            "protonvpn",
            "cloudflare",
            "cloudflareDns",
            "cloudflareTunnel",
            "caddyDns01",
            "splitHorizonProxy",
        ],
    ),
    (
        "Observability and Logging",
        [
            "observability",
            "nodeMetrics",
            "smartMonitoring",
            "logShipping",
            "caddyLogShipping",
        ],
    ),
    ("Backups", ["backup"]),
]

FENCE_OPEN_RE = re.compile(r"^\s*(```+(?!.*`)|~~~+)")
ATX_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}(?:\s|$)")
MDX_SPECIAL_RE = re.compile(r"[<>{}]")
MDX_REPLACEMENTS = {"<": "&lt;", ">": "&gt;", "{": "&#123;", "}": "&#125;"}


def escape_prose(text: str) -> str:
    return MDX_SPECIAL_RE.sub(lambda m: MDX_REPLACEMENTS[m.group(0)], text)


def escape_inline(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "`":
            bs = 0
            k = i - 1
            while k >= 0 and text[k] == "\\":
                bs += 1
                k -= 1
            if bs % 2 == 1:
                out.append("`")
                i += 1
                continue
            run_end = i
            while run_end < n and text[run_end] == "`":
                run_end += 1
            tick_len = run_end - i
            close_pos = -1
            j = run_end
            while j < n:
                if text[j] == "`":
                    c_end = j
                    while c_end < n and text[c_end] == "`":
                        c_end += 1
                    if c_end - j == tick_len:
                        close_pos = c_end
                        break
                    j = c_end
                else:
                    j += 1
            if close_pos != -1:
                out.append(text[i:close_pos])
                i = close_pos
            else:
                out.append(text[i:run_end])
                i = run_end
        else:
            next_tick = text.find("`", i)
            if next_tick == -1:
                out.append(escape_prose(text[i:]))
                break
            out.append(escape_prose(text[i:next_tick]))
            i = next_tick
    return "".join(out)


def escape_mdx(text: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    para_lines: list[str] = []
    fence_char = ""
    fence_len = 0

    def flush_para() -> None:
        if para_lines:
            out.append(escape_inline("\n".join(para_lines)))
            para_lines.clear()

    for line in lines:
        if fence_char:
            out.append(line)
            stripped = line.strip()
            if (
                len(stripped) >= fence_len
                and set(stripped) == {fence_char}
            ):
                fence_char = ""
                fence_len = 0
            continue
        m = FENCE_OPEN_RE.match(line)
        if m:
            flush_para()
            marker = m.group(1)
            fence_char = marker[0]
            fence_len = len(marker)
            out.append(line)
            continue
        if line.strip() == "":
            flush_para()
            out.append(line)
            continue
        if ATX_HEADING_RE.match(line):
            flush_para()
            out.append(escape_inline(line))
            continue
        para_lines.append(line)
    flush_para()
    return "\n".join(out)


def md_code_span(text: str, *, in_table: bool = False) -> str:
    clean = " ".join(text.splitlines())
    if in_table:
        clean = clean.replace("|", "\\|")
    runs = re.findall(r"`+", clean)
    max_run = max((len(r) for r in runs), default=0)
    delim = "`" * (max_run + 1)
    if clean.startswith("`") or clean.endswith("`") or (clean and clean.strip() == ""):
        return f"{delim} {clean} {delim}"
    return f"{delim}{clean}{delim}"


def md_table_code_span(text: str) -> str:
    return md_code_span(text, in_table=True)


def md_table_cell(text: str) -> str:
    collapsed = " ".join(str(text).split())
    return escape_mdx(collapsed).replace("|", "\\|")


def clean_decl_path(decl: object) -> str:
    if isinstance(decl, dict):
        return str(decl.get("name") or decl.get("url") or "")
    s = str(decl)
    if ", via option " in s:
        s = s.split(", via option ", 1)[0]
    return s


def load_options(path: Path) -> dict[str, dict]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {
        k: v
        for k, v in raw.items()
        if v.get("internal") is not True and v.get("visible") is not False
    }


def merge_options(nixos_opts: dict[str, dict], darwin_opts: dict[str, dict]) -> dict[str, dict]:
    merged: dict[str, dict] = {}
    for key in sorted(set(nixos_opts) | set(darwin_opts)):
        platforms: list[str] = []
        if key in nixos_opts:
            platforms.append("NixOS")
        if key in darwin_opts:
            platforms.append("Darwin")
        base = dict(nixos_opts.get(key) or darwin_opts[key])
        base["_platforms"] = platforms
        merged[key] = base
    return merged


def render_literal_value(label: str, val: object) -> tuple[str | None, str | None]:
    """Return (bullet_line, code_block) for default or example."""
    if val is None:
        return None, None
    if isinstance(val, dict):
        vtype = val.get("_type")
        text = str(val.get("text", "")).rstrip()
        if vtype == "literalMD":
            stripped = text.strip()
            if "\n" not in stripped:
                return f"- **{label}**: {escape_mdx(stripped)}", None
            return None, f"**{label}:**\n\n{escape_mdx(stripped)}"
    else:
        text = str(val).rstrip()

    if not text:
        return f"- **{label}**: `\"\"`", None
    if "\n" in text or len(text) > 80 or "`" in text:
        runs = re.findall(r"`+", text)
        max_run = max((len(r) for r in runs), default=0)
        delim = "`" * max(3, max_run + 1)
        return None, f"**{label}:**\n\n{delim}nix\n{text}\n{delim}"
    return f"- **{label}**: {md_code_span(text)}", None


def render_option(key: str, opt: dict, heading_level: str, show_platform: bool) -> list[str]:
    lines: list[str] = [f"{heading_level} {md_code_span(key)}", ""]
    desc = (opt.get("description") or "").strip()
    if desc:
        lines.append(escape_mdx(desc))
    else:
        lines.append("No description.")
    lines.append("")

    bullets: list[str] = [f"- **Type**: {md_code_span(str(opt.get('type', 'unspecified')))}"]
    extra_blocks: list[str] = []

    default_bullet, default_block = render_literal_value("Default", opt.get("default"))
    if default_bullet:
        bullets.append(default_bullet)
    if default_block:
        extra_blocks.append(default_block)

    example_bullet, example_block = render_literal_value("Example", opt.get("example"))
    if example_bullet:
        bullets.append(example_bullet)
    if example_block:
        extra_blocks.append(example_block)

    if opt.get("readOnly"):
        bullets.append("- **Read-only**: yes")

    platforms = opt.get("_platforms", [])
    if show_platform and platforms and platforms != ["NixOS", "Darwin"]:
        bullets.append(f"- **Platform**: {', '.join(platforms)}")

    decls: list[str] = []
    for d in opt.get("declarations", []):
        p = clean_decl_path(d)
        if p and p not in decls:
            decls.append(p)
    if decls:
        bullets.append(f"- **Declared in**: {', '.join(md_code_span(d) for d in decls)}")

    lines.extend(bullets)
    lines.append("")
    for block in extra_blocks:
        lines.append(block)
        lines.append("")
    return lines


def render_options_router(merged: dict[str, dict]) -> str:
    router_opts = {k: v for k, v in merged.items() if k.startswith("my.router.")}
    by_stem: dict[str, list[tuple[str, dict]]] = {}
    for key in sorted(router_opts):
        opt = router_opts[key]
        decls = opt.get("declarations", [])
        stem = Path(clean_decl_path(decls[0])).name if decls else "other.nix"
        by_stem.setdefault(stem, []).append((key, opt))

    lines: list[str] = [
        "---",
        "title: Router Options",
        "description: Generated NixOS module option reference for my.router.*.",
        "---",
        "",
        "Auto-generated from `modules/router/*.nix` via `nixosOptionsDoc`. Regenerate with `bin/gen-docs-reference.sh`.",
        "",
    ]

    known_stems = {stem for stem, _ in ROUTER_SUBMODULE_ORDER}
    ordered_groups: list[tuple[str, str]] = [
        (stem, label) for stem, label in ROUTER_SUBMODULE_ORDER if stem in by_stem
    ]
    for stem in sorted(s for s in by_stem if s not in known_stems):
        label = stem.removesuffix(".nix").replace("-", " ").title()
        ordered_groups.append((stem, label))

    for stem, label in ordered_groups:
        lines.append(f"## {label}")
        lines.append("")
        for key, opt in by_stem[stem]:
            lines.extend(render_option(key, opt, "###", show_platform=False))

    return "\n".join(lines).rstrip() + "\n"


def render_options_services(merged: dict[str, dict]) -> str:
    svc_opts = {k: v for k, v in merged.items() if not k.startswith("my.router.")}
    by_ns: dict[str, list[tuple[str, dict]]] = {}
    for key in sorted(svc_opts):
        opt = svc_opts[key]
        loc = opt.get("loc") or key.split(".")
        ns = loc[1] if len(loc) > 1 else "other"
        by_ns.setdefault(ns, []).append((key, opt))

    assigned = {ns for _, nss in SERVICE_CATEGORIES for ns in nss}
    remaining = sorted(ns for ns in by_ns if ns not in assigned)

    categories: list[tuple[str, list[str]]] = [
        (cat, [ns for ns in nss if ns in by_ns]) for cat, nss in SERVICE_CATEGORIES
    ]
    if remaining:
        categories.append(("Homelab Services", remaining))

    lines: list[str] = [
        "---",
        "title: Service and System Options",
        "description: Generated NixOS and Darwin module option reference for non-router my.* options.",
        "---",
        "",
        "Auto-generated from NixOS and Darwin `modules/**/*.nix` via `nixosOptionsDoc`. Regenerate with `bin/gen-docs-reference.sh`.",
        "",
    ]

    for cat_title, namespaces in categories:
        if not namespaces:
            continue
        lines.append(f"## {cat_title}")
        lines.append("")
        for ns in namespaces:
            lines.append(f"### {md_code_span('my.' + ns)}")
            lines.append("")
            for key, opt in by_ns[ns]:
                lines.extend(render_option(key, opt, "####", show_platform=True))

    return "\n".join(lines).rstrip() + "\n"


def render_fleet_inventory(fleet: dict) -> str:
    lines: list[str] = [
        "---",
        "title: Fleet and Service Inventory",
        "description: Nix-derived inventory of fleet hosts, exposed services and vhosts, Headscale ACLs, and VLAN segments.",
        "---",
        "",
        "Auto-generated from `machines/`, `deploy.nodes`, `lib.my.sshHostKeys`, and `nixosConfigurations.pp-router1`. Regenerate with `bin/gen-docs-reference.sh`.",
        "",
    ]

    segments = fleet.get("networkSegments", {})
    main_seg = segments.get("main", {})
    main_subnet = main_seg.get("subnet", "10.0.0")
    lan_ip_by_host: dict[str, str] = {"pp-router1": f"{main_subnet}.1"}
    for seg in segments.values():
        subnet = seg.get("subnet", "")
        for res in seg.get("reservations", []):
            lan_ip_by_host[res["hostname"]] = f"{subnet}.{res['ip']}"
    host_by_lan_ip: dict[str, str] = {ip: host for host, ip in lan_ip_by_host.items()}

    # 1. Hosts
    lines.extend([
        "## Hosts",
        "",
        "| Host | Class | Platform | Deploy Target | Remote Build | LAN IP | SSH Host Key |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ])
    for host in sorted(fleet.get("hosts", {})):
        info = fleet["hosts"][host]
        deploy = info.get("deploy")
        deploy_target = md_table_code_span(deploy["hostname"]) if deploy else "-"
        remote_build = ("yes" if deploy.get("remoteBuild") else "no") if deploy else "-"
        lan_ip = md_table_code_span(lan_ip_by_host[host]) if host in lan_ip_by_host else "-"
        ssh_key = md_table_code_span(info["sshHostKey"]) if info.get("sshHostKey") else "-"
        lines.append(
            f"| {md_table_code_span(host)} | {md_table_cell(info['class'])} | {md_table_code_span(info['platform'])} | {deploy_target} | {remote_build} | {lan_ip} | {ssh_key} |"
        )
    lines.append("")

    # 2. Exposed Services and Vhosts
    local_a: dict[str, str] = {}
    local_cnames: list[tuple[str, str]] = []
    for entry in fleet.get("extraLocalData", []):
        parts = entry.split()
        if len(parts) >= 3 and parts[1] == "A":
            local_a[parts[0].rstrip(".")] = parts[2]
        elif len(parts) >= 3 and parts[1] == "CNAME":
            local_cnames.append((parts[0].rstrip("."), parts[2].rstrip(".")))

    homepage_by_domain: dict[str, list[str]] = {}
    for group in fleet.get("homepageServices", []):
        for entries in group.values():
            for item in entries:
                for svc_name, meta in item.items():
                    parsed = urlparse(meta.get("href", ""))
                    if parsed.hostname:
                        desc = meta.get("description", "")
                        label = f"{svc_name} ({desc})" if desc else svc_name
                        homepage_by_domain.setdefault(parsed.hostname, []).append(label)

    cf_aaaa: dict[str, str] = {}
    cf_txt: list[tuple[str, str]] = []
    for rec in fleet.get("cloudflareDnsRecords", []):
        rtype = rec.get("type")
        if rtype == "AAAA":
            cf_aaaa[rec["name"]] = rec["content"]
        elif rtype == "TXT":
            cf_txt.append((rec["name"], rec["content"]))

    tunnel_ingress: dict[str, str] = fleet.get("cloudflareTunnelIngress", {})
    caddy_vhosts: dict[str, dict] = fleet.get("caddyVhosts", {})

    probe_by_domain: dict[str, str] = {}
    for url in fleet.get("blackbox", {}).get("httpTargets", []):
        host = urlparse(url).hostname
        if host:
            probe_by_domain[host] = url
    for url in fleet.get("blackbox", {}).get("authHttpTargets", []):
        host = urlparse(url).hostname
        if host:
            probe_by_domain[host] = f"{url} (auth)"

    domains: set[str] = set()
    headscale_domain: str | None = None
    for vhost_key in caddy_vhosts:
        if vhost_key.startswith("http://:"):
            continue
        if vhost_key.startswith("https://"):
            parsed = urlparse(vhost_key)
            if parsed.hostname:
                headscale_domain = parsed.hostname
                domains.add(parsed.hostname)
        else:
            domains.add(vhost_key)
    domains.update(cf_aaaa.keys())
    domains.update(tunnel_ingress.keys())
    domains.update(k for k in local_a if k.endswith(fleet.get("publicDomain", "")))

    lines.extend([
        "## Exposed Services and Vhosts",
        "",
        "| Domain | Service | Exposure | LAN Target | Public DNS / Tunnel | Blackbox Probe |",
        "| --- | --- | --- | --- | --- | --- |",
    ])

    for domain in sorted(domains):
        svc_labels = homepage_by_domain.get(domain, [])
        if svc_labels:
            svc_cell = md_table_cell(", ".join(svc_labels))
        elif domain == headscale_domain:
            svc_cell = "Headscale control plane"
        elif domain == fleet.get("publicDomain"):
            svc_cell = "Personal site"
        elif domain == f"www.{fleet.get('publicDomain')}":
            svc_cell = "Redirect to apex"
        elif domain == f"home.{fleet.get('publicDomain')}":
            svc_cell = "Homepage dashboard"
        elif domain == f"share.{fleet.get('publicDomain')}":
            svc_cell = "Git Pages (Cloudflare Access)"
        else:
            svc_cell = "-"

        lan_ip = local_a.get(domain)
        is_tunnel = domain in tunnel_ingress
        is_aaaa = domain in cf_aaaa
        is_wan_headscale = domain == headscale_domain

        if is_tunnel and domain in caddy_vhosts:
            exposure = "Public + LAN (Tunnel + Caddy)"
        elif is_tunnel:
            exposure = "Public (Cloudflare Tunnel)"
        elif is_wan_headscale:
            exposure = "Public WAN :9443 + LAN"
        elif lan_ip and lan_ip != f"{main_subnet}.1":
            target_host = host_by_lan_ip.get(lan_ip, lan_ip)
            exposure = f"LAN + Tailnet ({target_host} split-horizon)"
        elif is_aaaa or domain in caddy_vhosts:
            exposure = "LAN + Tailnet (Router Caddy)"
        else:
            exposure = "LAN only"

        lan_cell = md_table_code_span(lan_ip) if lan_ip else "-"

        pub_parts: list[str] = []
        if is_tunnel:
            pub_parts.append(
                f"Tunnel -&gt; {md_table_code_span(tunnel_ingress[domain])}"
            )
        if is_aaaa:
            pub_parts.append(
                f"AAAA -&gt; {md_table_code_span(cf_aaaa[domain])}"
            )
        if is_wan_headscale:
            pub_parts.append("Gray-cloud DDNS :9443")
        pub_cell = "; ".join(pub_parts) if pub_parts else "-"

        probe = probe_by_domain.get(domain)
        probe_cell = md_table_code_span(probe) if probe else "-"

        lines.append(
            f"| {md_table_code_span(domain)} | {svc_cell} | {md_table_cell(exposure)} | {lan_cell} | {pub_cell} | {probe_cell} |"
        )
    lines.append("")

    if local_cnames or cf_txt:
        lines.extend([
            "### Extra Local DNS and Mail TXT Records",
            "",
            "| Type | Name | Target / Value |",
            "| --- | --- | --- |",
        ])
        for name, target in sorted(local_cnames):
            lines.append(
                f"| `CNAME` | {md_table_code_span(name)} | {md_table_code_span(target)} |"
            )
        for name, content in sorted(cf_txt):
            lines.append(
                f"| `TXT` | {md_table_code_span(name)} | {md_table_code_span(content)} |"
            )
        lines.append("")

    canary = fleet.get("blackbox", {}).get("proxyCanary")
    if canary:
        lines.extend([
            "### Proxy Canary",
            "",
            "| Server Name | Probe URL |",
            "| --- | --- |",
            f"| {md_table_code_span(canary.get('serverName', ''))} | {md_table_code_span(canary.get('url', ''))} |",
            "",
        ])

    # 3. Headscale ACL Policy
    policy = fleet.get("headscalePolicy", {})
    lines.extend([
        "## Headscale ACL Policy",
        "",
        "| # | Action | Protocol | Source | Destination |",
        "| --- | --- | --- | --- | --- |",
    ])
    for idx, rule in enumerate(policy.get("acls", []), start=1):
        action = md_table_code_span(str(rule.get("action", "")))
        proto = md_table_code_span(str(rule.get("proto", "any")))
        srcs = ", ".join(md_table_code_span(s) for s in rule.get("src", []))
        dsts = ", ".join(md_table_code_span(d) for d in rule.get("dst", []))
        lines.append(f"| {idx} | {action} | {proto} | {srcs} | {dsts} |")
    lines.append("")

    groups = policy.get("groups", {})
    tag_owners = policy.get("tagOwners", {})
    if groups or tag_owners:
        lines.extend([
            "### Tag Owners and Groups",
            "",
            "| Kind | Name | Members / Owners |",
            "| --- | --- | --- |",
        ])
        for gname in sorted(groups):
            members = ", ".join(md_table_code_span(m) for m in groups[gname])
            lines.append(f"| Group | {md_table_code_span(gname)} | {members} |")
        for tag in sorted(tag_owners):
            owners = ", ".join(md_table_code_span(o) for o in tag_owners[tag])
            lines.append(f"| Tag | {md_table_code_span(tag)} | {owners} |")
        lines.append("")

    # 4. VLAN Segments and DHCP Reservations
    lines.extend([
        "## VLAN Segments and DHCP Reservations",
        "",
        "| Segment | VLAN | Subnet | DHCP Range | Isolation | mDNS | Allowed From | Allowed To |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ])
    reservations: list[tuple[str, str, str, str]] = []
    for seg_name, seg in sorted(segments.items(), key=lambda kv: kv[1].get("vlan", 0)):
        subnet = seg.get("subnet", "")
        dr = seg.get("dhcpRange", {})
        dhcp_range = f"{subnet}.{dr.get('start', '?')} - {subnet}.{dr.get('end', '?')}"
        mdns_str = "yes" if seg.get("mdns") else "no"
        allow_from = ", ".join(md_table_code_span(x) for x in seg.get("allowAccessFrom", [])) or "-"
        allow_to = ", ".join(md_table_code_span(x) for x in seg.get("allowAccessTo", [])) or "-"
        lines.append(
            f"| {md_table_code_span(seg_name)} | {md_table_code_span(str(seg.get('vlan', '')))} | {md_table_code_span(subnet + '.0/24')} | {md_table_code_span(dhcp_range)} | {md_table_code_span(seg.get('isolation', ''))} | {mdns_str} | {allow_from} | {allow_to} |"
        )
        for res in seg.get("reservations", []):
            reservations.append(
                (
                    res["hostname"],
                    seg_name,
                    f"{subnet}.{res['ip']}",
                    res["mac"].lower(),
                )
            )
    lines.append("")

    if reservations:
        lines.extend([
            "### DHCP Reservations",
            "",
            "| Hostname | Segment | IP Address | MAC Address |",
            "| --- | --- | --- | --- |",
        ])
        for hostname, seg_name, ip_addr, mac in sorted(reservations):
            lines.append(
                f"| {md_table_code_span(hostname)} | {md_table_code_span(seg_name)} | {md_table_code_span(ip_addr)} | {md_table_code_span(mac)} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nixos-options", type=Path, required=True)
    parser.add_argument("--darwin-options", type=Path, required=True)
    parser.add_argument("--fleet-json", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()

    nixos_opts = load_options(args.nixos_options)
    darwin_opts = load_options(args.darwin_options)
    merged = merge_options(nixos_opts, darwin_opts)
    fleet = json.loads(args.fleet_json.read_text(encoding="utf-8"))

    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "options-router.md").write_text(
        render_options_router(merged), encoding="utf-8"
    )
    (args.out_dir / "options-services.md").write_text(
        render_options_services(merged), encoding="utf-8"
    )
    (args.out_dir / "fleet-inventory.md").write_text(
        render_fleet_inventory(fleet), encoding="utf-8"
    )


if __name__ == "__main__":
    main()

// @ts-check
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import sitemap from "@astrojs/sitemap";
import starlight from "@astrojs/starlight";
import { defineConfig } from "astro/config";
import mermaid from "astro-mermaid";

const docsSite =
  process.env.DOCS_SITE || "https://pages.prestonperanich.com/dotfiles/";
const docsBase = process.env.DOCS_BASE?.replace(/\/+$/, "") || "";

/** @param {string} base */
function prefixBaseLinks(base) {
  const prefix = base.replace(/\/+$/, "");
  return {
    name: "prefix-base-links",
    hooks: {
      /** @param {{ dir: URL }} ctx */
      "astro:build:done": ({ dir }) => {
        if (!prefix) return;
        const root = fileURLToPath(dir);
        const escaped = prefix.slice(1).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        const re = new RegExp(`href="/(?!/|${escaped}(?:/|"|#|\\?))`, "g");
        /** @param {string} d */
        const visit = (d) => {
          for (const entry of readdirSync(d, { withFileTypes: true })) {
            const full = join(d, entry.name);
            if (entry.isDirectory()) {
              visit(full);
            } else if (entry.name.endsWith(".html")) {
              const html = readFileSync(full, "utf8");
              const updated = html.replace(re, `href="${prefix}/`);
              if (updated !== html) writeFileSync(full, updated);
            }
          }
        };
        visit(root);
        const redirectsFile = join(root, "_redirects");
        if (existsSync(redirectsFile)) {
          /** @param {string} p */
          const prefixPath = (p) =>
            p.startsWith("/") &&
            !p.startsWith("//") &&
            p !== prefix &&
            !p.startsWith(`${prefix}/`)
              ? `${prefix}${p}`
              : p;
          const raw = readFileSync(redirectsFile, "utf8");
          const updated = raw
            .split("\n")
            .map((line) => {
              const trimmed = line.trim();
              if (!trimmed || trimmed.startsWith("#")) return line;
              const parts = trimmed.split(/\s+/);
              if (parts.length < 2) return line;
              parts[0] = prefixPath(parts[0]);
              parts[1] = prefixPath(parts[1]);
              return parts.join(" ");
            })
            .join("\n");
          if (updated !== raw) writeFileSync(redirectsFile, updated);
        }
      },
    },
  };
}

export default defineConfig({
  site: docsSite,
  ...(docsBase ? { base: docsBase } : {}),
  integrations: [
    ...(docsBase ? [prefixBaseLinks(docsBase)] : []),
    mermaid({
      mermaidConfig: {
        themeCSS: [
          ".edgeLabel, .edgeLabel p, .edgeLabel span, .labelBkg { background-color: var(--pp-mermaid-label-bg) !important; color: var(--pp-mermaid-text) !important; }",
          ".edgeLabel rect { fill: var(--pp-mermaid-label-bg) !important; opacity: 1 !important; }",
          ".cluster-label text, .cluster-label span, .cluster-label p { fill: var(--pp-mermaid-text) !important; color: var(--pp-mermaid-text) !important; }",
        ].join("\n"),
      },
    }),
    sitemap(),
    starlight({
      title: "Dotfiles",
      description:
        "Operator handbook and Nix reference for a dendritic flake-parts homelab and workstation fleet.",
      favicon: "/favicon.svg",
      customCss: [
        "@fontsource-variable/dm-sans",
        "@fontsource/ibm-plex-mono/400.css",
        "@fontsource/ibm-plex-mono/500.css",
        "@fontsource/ibm-plex-mono/600.css",
        "./src/styles/custom.css",
      ],
      editLink: {
        baseUrl:
          "https://gitea.prestonperanich.com/pperanich/dotfiles/_edit/main/docs/",
      },
      social: [
        {
          icon: "seti:git",
          label: "Gitea",
          href: "https://gitea.prestonperanich.com/pperanich/dotfiles",
        },
        {
          icon: "github",
          label: "GitHub",
          href: "https://github.com/pperanich/dotfiles",
        },
      ],
      sidebar: [
        {
          label: "Architecture",
          items: [
            {
              label: "Flake & Modules",
              slug: "architecture/flake-and-modules",
            },
            { label: "Fleet Topology", slug: "architecture/fleet-topology" },
            {
              label: "Networking & Exposure",
              slug: "architecture/networking-and-exposure",
            },
            {
              label: "Tailnet & Remote Access",
              slug: "architecture/tailnet-and-remote-access",
            },
          ],
        },
        {
          label: "Hosts",
          items: [
            { label: "pp-router1", slug: "hosts/pp-router1" },
            { label: "pp-nas1", slug: "hosts/pp-nas1" },
            { label: "pp-wsl1", slug: "hosts/pp-wsl1" },
            {
              label: "Workstations (pp-ml1 & pp-ms1)",
              slug: "hosts/workstations",
            },
            { label: "pp-rpi1", slug: "hosts/pp-rpi1" },
          ],
        },
        {
          label: "Guides",
          items: [
            {
              label: "Operating the Fleet",
              slug: "guides/operating-the-fleet",
            },
            { label: "Adding a Machine", slug: "guides/adding-a-machine" },
            { label: "Hermes Host Setup", slug: "guides/hermes-host-setup" },
            { label: "Adding a Service", slug: "guides/adding-a-service" },
            { label: "Secrets & Key Management", slug: "guides/secrets" },
            {
              label: "Backups & Recovery",
              slug: "guides/backups-and-recovery",
            },
            {
              label: "Private Machines & Templates",
              slug: "guides/private-machines",
            },
            { label: "Troubleshooting", slug: "guides/troubleshooting" },
          ],
        },
        {
          label: "Services",
          items: [
            { label: "Router Module", slug: "services/router" },
            {
              label: "Observability & Alerting",
              slug: "services/observability",
            },
            {
              label: "Gitea, CI & Git Pages",
              slug: "services/gitea-ci-and-pages",
            },
            {
              label: "AI Agents (Hermes)",
              slug: "services/ai-agents",
            },
            { label: "Homelab Apps", slug: "services/homelab-apps" },
          ],
        },
        {
          label: "Tooling",
          items: [
            {
              label: "Scripts & Custom Packages",
              slug: "tooling/scripts-and-packages",
            },
            { label: "agent-kit", slug: "tooling/agent-kit" },
            { label: "Authoring Modules", slug: "tooling/authoring-modules" },
          ],
        },
        {
          label: "Reference",
          collapsed: true,
          items: [
            {
              label: "Fleet & Service Inventory",
              slug: "reference/generated/fleet-inventory",
            },
            {
              label: "Router Options",
              slug: "reference/generated/options-router",
            },
            {
              label: "Service & System Options",
              slug: "reference/generated/options-services",
            },
            { label: "Backlog", slug: "reference/backlog" },
          ],
        },
        {
          label: "Decisions",
          collapsed: true,
          items: [
            { label: "ADR Index", slug: "decisions" },
            {
              label: "0001: Headscale Replaces WireGuard",
              slug: "decisions/0001-headscale-replaces-wireguard-mesh",
            },
            {
              label: "0002: Kanidm (Withdrawn)",
              slug: "decisions/0002-kanidm-identity-provider",
            },
            {
              label: "0003: Git History Not Purged",
              slug: "decisions/0003-git-history-is-not-purged",
            },
            {
              label: "0004: Google Drive Offsite Tier",
              slug: "decisions/0004-google-drive-is-the-only-offsite-tier",
            },
            {
              label: "0005: nixpkgs-unstable for Every Host",
              slug: "decisions/0005-nixpkgs-unstable-for-every-host",
            },
            {
              label: "0006: Credentials Left Unrotated",
              slug: "decisions/0006-credentials-left-unrotated",
            },
            {
              label: "0007: Accepted Root Equivalents",
              slug: "decisions/0007-accepted-root-equivalents",
            },
            {
              label: "0008: Deploys Log In as Root",
              slug: "decisions/0008-deploys-log-in-as-root",
            },
            {
              label: "0009: hermes-agent Own nixpkgs",
              slug: "decisions/0009-hermes-agent-keeps-its-own-nixpkgs",
            },
            {
              label: "0010: Bare-Metal Hermes GUI User",
              slug: "decisions/0010-pp-ms1-bare-metal-hermes-gui-user",
            },
            {
              label: "0011: Retire git-token-broker",
              slug: "decisions/0011-retire-git-token-broker",
            },
            {
              label: "0012: Direct-to-main App Auto-Merge",
              slug: "decisions/0012-direct-main-automerge-for-app-repos",
            },
          ],
        },
      ],
    }),
  ],
});

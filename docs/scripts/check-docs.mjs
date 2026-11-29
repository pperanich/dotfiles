import { existsSync, readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const siteRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const docsRoot = join(siteRoot, "src", "content", "docs");
const astroConfigPath = join(siteRoot, "astro.config.mjs");
const redirectsPath = join(siteRoot, "public", "_redirects");

function collectDocFiles(dir, out = []) {
  if (!existsSync(dir)) return out;
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      collectDocFiles(full, out);
    } else if (entry.isFile() && /\.(?:md|mdx)$/.test(entry.name)) {
      out.push(full);
    }
  }
  return out;
}

function fileToSlug(relPosix) {
  const withoutExt = relPosix.replace(/\.(?:md|mdx)$/, "");
  if (withoutExt === "index") return "/";
  if (withoutExt.endsWith("/index")) {
    return `/${withoutExt.slice(0, -"/index".length)}/`;
  }
  return `/${withoutExt}/`;
}

function normalizeSlug(raw) {
  const cleaned = raw.trim().split("#")[0].split("?")[0];
  if (cleaned === "" || cleaned === "/") return "/";
  const trimmed = cleaned.replace(/^\/+|\/+$/g, "");
  if (trimmed === "index") return "/";
  const withoutIndex = trimmed.endsWith("/index")
    ? trimmed.slice(0, -"/index".length)
    : trimmed;
  return `/${withoutIndex}/`;
}

function stripFrontmatter(raw) {
  const match = /^---\r?\n([\s\S]*?)\r?\n---\r?\n?/.exec(raw);
  if (!match) return { frontmatter: null, body: raw, bodyStartLine: 1 };
  const fmLines = match[0].split(/\r?\n/).length - 1;
  return {
    frontmatter: match[1],
    body: raw.slice(match[0].length),
    bodyStartLine: fmLines + 1,
  };
}

function hasNonEmptyYamlField(frontmatter, field) {
  const lines = frontmatter.split(/\r?\n/);
  const fieldRe = new RegExp(`^${field}:\\s*(.*)$`);
  for (let i = 0; i < lines.length; i++) {
    const match = fieldRe.exec(lines[i]);
    if (!match) continue;
    const val = match[1].trim();
    if (!val || /^(?:""|'')\s*(?:#.*)?$/.test(val) || val.startsWith("#")) {
      return false;
    }
    if (/^[|>](?:[+-][1-9]?|[1-9][+-]?)?(?:\s+(?:#.*)?)?$/.test(val)) {
      for (let j = i + 1; j < lines.length; j++) {
        const nextLine = lines[j];
        if (nextLine.trim() === "") continue;
        if (/^\s/.test(nextLine)) return true;
        return false;
      }
      return false;
    }
    return true;
  }
  return false;
}

function blankInlineCodeInParagraph(para) {
  let out = "";
  let i = 0;
  const n = para.length;
  while (i < n) {
    if (para[i] === "`") {
      let bs = 0;
      for (let k = i - 1; k >= 0 && para[k] === "\\"; k -= 1) bs += 1;
      if (bs % 2 === 1) {
        out += "`";
        i += 1;
        continue;
      }
      let runEnd = i;
      while (runEnd < n && para[runEnd] === "`") runEnd += 1;
      const tickLen = runEnd - i;
      let closePos = -1;
      let j = runEnd;
      while (j < n) {
        if (para[j] === "`") {
          let cEnd = j;
          while (cEnd < n && para[cEnd] === "`") cEnd += 1;
          if (cEnd - j === tickLen) {
            closePos = cEnd;
            break;
          }
          j = cEnd;
        } else {
          j += 1;
        }
      }
      if (closePos !== -1) {
        for (let k = i; k < closePos; k += 1) {
          out += para[k] === "\n" ? "\n" : " ";
        }
        i = closePos;
      } else {
        out += para.slice(i, runEnd);
        i = runEnd;
      }
    } else {
      const nextTick = para.indexOf("`", i);
      if (nextTick === -1) {
        out += para.slice(i);
        break;
      }
      out += para.slice(i, nextTick);
      i = nextTick;
    }
  }
  return out;
}

function blankInlineCode(text) {
  return text
    .split(/(\n[ \t]*\n)/)
    .map((chunk, idx) =>
      idx % 2 === 1 ? chunk : blankInlineCodeInParagraph(chunk),
    )
    .join("");
}

function countNewlinesBefore(str, idx) {
  let count = 0;
  for (let i = 0; i < idx; i += 1) {
    if (str[i] === "\n") count += 1;
  }
  return count;
}

function validateTarget(relPosix, lineNo, rawTarget, validSlugs, errors) {
  if (
    !rawTarget ||
    rawTarget.startsWith("#") ||
    rawTarget.startsWith("http://") ||
    rawTarget.startsWith("https://") ||
    rawTarget.startsWith("mailto:") ||
    rawTarget.startsWith("tel:")
  ) {
    return;
  }

  const targetPath = rawTarget.split("#")[0].split("?")[0];
  if (!targetPath) return;

  if (targetPath.startsWith("/")) {
    if (targetPath.startsWith("//")) return;
    const normalized = normalizeSlug(targetPath);
    if (!validSlugs.has(normalized)) {
      errors.push(
        `${relPosix}:${lineNo}: broken internal doc link "${rawTarget}"`,
      );
    }
    return;
  }

  const fromDir = dirname(join(docsRoot, relPosix));
  const resolved = resolve(fromDir, targetPath);
  const docsRootWithSep = docsRoot.endsWith(sep) ? docsRoot : docsRoot + sep;
  if (resolved !== docsRoot && !resolved.startsWith(docsRootWithSep)) {
    errors.push(
      `${relPosix}:${lineNo}: repo-escaping relative link "${rawTarget}"`,
    );
    return;
  }

  const relTarget = relative(docsRoot, resolved).split("\\").join("/");
  const targetSlug = normalizeSlug(relTarget.replace(/\.(?:md|mdx)$/, ""));
  if (!validSlugs.has(targetSlug)) {
    errors.push(
      `${relPosix}:${lineNo}: broken relative doc link "${rawTarget}"`,
    );
  }
}

function checkFile(relPosix, raw, validSlugs) {
  const errors = [];
  const { frontmatter, body, bodyStartLine } = stripFrontmatter(raw);

  if (frontmatter === null) {
    errors.push(`${relPosix}:1: missing YAML frontmatter`);
  } else {
    if (!hasNonEmptyYamlField(frontmatter, "title")) {
      errors.push(`${relPosix}:1: frontmatter missing title`);
    }
    if (!hasNonEmptyYamlField(frontmatter, "description")) {
      errors.push(`${relPosix}:1: frontmatter missing description`);
    }
    const fmLines = frontmatter.split(/\r?\n/);
    for (let i = 0; i < fmLines.length; i++) {
      const fmLineNo = i + 2;
      const fmLine = fmLines[i];
      if (fmLine.includes("/Users/")) {
        errors.push(`${relPosix}:${fmLineNo}: local /Users/ path found`);
      }
      if (/<!--\s*TODO\b/i.test(fmLine)) {
        errors.push(`${relPosix}:${fmLineNo}: TODO placeholder found`);
      }
      const linkMatch =
        /^\s*-?\s*link:\s*["']?([^"'\s#]+(?:#[^"'\s]*)?)["']?\s*$/.exec(fmLine);
      if (linkMatch) {
        validateTarget(relPosix, fmLineNo, linkMatch[1], validSlugs, errors);
      }
    }
  }

  const lines = body.split(/\r?\n/);
  const nonFenceLines = [];
  let fenceChar = "";
  let fenceLen = 0;

  for (let i = 0; i < lines.length; i++) {
    const lineNo = bodyStartLine + i;
    const line = lines[i];

    if (line.includes("/Users/")) {
      errors.push(`${relPosix}:${lineNo}: local /Users/ path found`);
    }
    if (/<!--\s*TODO\b/i.test(line)) {
      errors.push(`${relPosix}:${lineNo}: TODO placeholder found`);
    }

    if (fenceChar) {
      nonFenceLines.push("");
      const trimmed = line.trim();
      if (
        trimmed.length >= fenceLen &&
        [...trimmed].every((c) => c === fenceChar)
      ) {
        fenceChar = "";
        fenceLen = 0;
      }
      continue;
    }

    const fenceMatch = /^\s*(```+(?!.*`)|~~~+)/.exec(line);
    if (fenceMatch) {
      fenceChar = fenceMatch[1][0];
      fenceLen = fenceMatch[1].length;
      nonFenceLines.push("");
      continue;
    }

    nonFenceLines.push(line);
  }

  const sanitizedProse = blankInlineCode(nonFenceLines.join("\n"));
  for (const match of sanitizedProse.matchAll(
    /(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g,
  )) {
    const lineNo =
      bodyStartLine + countNewlinesBefore(sanitizedProse, match.index);
    validateTarget(relPosix, lineNo, match[1], validSlugs, errors);
  }
  for (const match of sanitizedProse.matchAll(
    /\bhref=(?:"([^"]+)"|'([^']+)')/g,
  )) {
    const lineNo =
      bodyStartLine + countNewlinesBefore(sanitizedProse, match.index);
    validateTarget(relPosix, lineNo, match[1] ?? match[2], validSlugs, errors);
  }

  return errors;
}

function skipJsString(src, i) {
  const quote = src[i];
  let j = i + 1;
  while (j < src.length) {
    if (src[j] === "\\") {
      j += 2;
      continue;
    }
    if (src[j] === quote) return j + 1;
    j += 1;
  }
  return src.length;
}

function skipWsAndComments(src, i) {
  const n = src.length;
  while (i < n) {
    const ch = src[i];
    if (/\s/.test(ch)) {
      i += 1;
    } else if (ch === "/" && src[i + 1] === "/") {
      const nl = src.indexOf("\n", i + 2);
      i = nl === -1 ? n : nl + 1;
    } else if (ch === "/" && src[i + 1] === "*") {
      const close = src.indexOf("*/", i + 2);
      i = close === -1 ? n : close + 2;
    } else {
      break;
    }
  }
  return i;
}

function findMatchingDelim(src, openIdx, openChar, closeChar) {
  let depth = 0;
  let i = openIdx;
  while (i < src.length) {
    i = skipWsAndComments(src, i);
    if (i >= src.length) break;
    const ch = src[i];
    if (ch === '"' || ch === "'" || ch === "`") {
      i = skipJsString(src, i);
      continue;
    }
    if (ch === openChar) depth += 1;
    else if (ch === closeChar) {
      depth -= 1;
      if (depth === 0) return i;
    }
    i += 1;
  }
  return -1;
}

function extractSidebarSlice(rawConfig) {
  let i = 0;
  const n = rawConfig.length;
  while (i < n) {
    i = skipWsAndComments(rawConfig, i);
    if (i >= n) break;
    const ch = rawConfig[i];
    if (ch === '"' || ch === "'" || ch === "`") {
      i = skipJsString(rawConfig, i);
      continue;
    }
    if (/[A-Za-z_$]/.test(ch)) {
      let end = i + 1;
      while (end < n && /[A-Za-z0-9_$]/.test(rawConfig[end])) end += 1;
      const ident = rawConfig.slice(i, end);
      if (ident === "sidebar") {
        const colon = skipWsAndComments(rawConfig, end);
        if (rawConfig[colon] === ":") {
          const arrStart = skipWsAndComments(rawConfig, colon + 1);
          if (rawConfig[arrStart] === "[") {
            const arrEnd = findMatchingDelim(rawConfig, arrStart, "[", "]");
            if (arrEnd !== -1) return rawConfig.slice(arrStart, arrEnd + 1);
          }
        }
      }
      i = end;
      continue;
    }
    i += 1;
  }
  return null;
}

function scanObjectPropertyStrings(src, onProp) {
  let i = 0;
  const n = src.length;
  while (i < n) {
    i = skipWsAndComments(src, i);
    if (i >= n) break;
    const ch = src[i];
    if (ch === '"' || ch === "'" || ch === "`") {
      i = skipJsString(src, i);
      continue;
    }
    if (/[A-Za-z_$]/.test(ch)) {
      let end = i + 1;
      while (end < n && /[A-Za-z0-9_$]/.test(src[end])) end += 1;
      const ident = src.slice(i, end);
      const colon = skipWsAndComments(src, end);
      if (src[colon] === ":") {
        const valIdx = skipWsAndComments(src, colon + 1);
        const valCh = src[valIdx];
        if (valCh === '"' || valCh === "'") {
          const strEnd = skipJsString(src, valIdx);
          onProp(ident, "string", src.slice(valIdx + 1, strEnd - 1));
          i = strEnd;
          continue;
        }
        if (valCh === "{") {
          const closeBrace = findMatchingDelim(src, valIdx, "{", "}");
          if (closeBrace !== -1) {
            onProp(ident, "object", src.slice(valIdx, closeBrace + 1));
          }
        }
      }
      i = end;
      continue;
    }
    i += 1;
  }
}

function checkSidebar(relFiles, validSlugs) {
  const errors = [];
  if (!existsSync(astroConfigPath)) {
    return ["astro.config.mjs: missing file"];
  }
  const rawConfig = readFileSync(astroConfigPath, "utf8");
  const sidebarSlice = extractSidebarSlice(rawConfig);
  if (sidebarSlice === null) {
    return ["astro.config.mjs: missing sidebar configuration"];
  }

  const explicitSlugs = new Set();
  const autogenerateDirs = [];

  scanObjectPropertyStrings(sidebarSlice, (key, kind, val) => {
    if (kind === "string" && key === "slug") {
      const normalized = normalizeSlug(val);
      explicitSlugs.add(normalized);
      if (!validSlugs.has(normalized)) {
        errors.push(
          `astro.config.mjs: sidebar slug "${val}" does not exist under src/content/docs/`,
        );
      }
    } else if (kind === "string" && key === "link") {
      if (val.startsWith("/") && !val.startsWith("//")) {
        const normalized = normalizeSlug(val);
        explicitSlugs.add(normalized);
        if (!validSlugs.has(normalized)) {
          errors.push(
            `astro.config.mjs: sidebar link "${val}" does not exist under src/content/docs/`,
          );
        }
      }
    } else if (kind === "object" && key === "autogenerate") {
      scanObjectPropertyStrings(val, (subKey, subKind, subVal) => {
        if (subKind === "string" && subKey === "directory") {
          const dir = subVal.replace(/^\/+|\/+$/g, "");
          autogenerateDirs.push(dir);
          if (!relFiles.some((rel) => rel.startsWith(`${dir}/`))) {
            errors.push(
              `astro.config.mjs: autogenerate directory "${dir}" matches no docs`,
            );
          }
        }
      });
    }
  });

  for (const rel of relFiles) {
    const slug = fileToSlug(rel);
    if (slug === "/") continue;
    const coveredBySlug = explicitSlugs.has(slug);
    const coveredByAuto = autogenerateDirs.some((dir) =>
      rel.startsWith(`${dir}/`),
    );
    if (!coveredBySlug && !coveredByAuto) {
      errors.push(`${rel}: page is not covered by astro.config.mjs sidebar`);
    }
  }

  return errors;
}

function checkRedirects(validSlugs) {
  const errors = [];
  if (!existsSync(redirectsPath)) {
    return ["public/_redirects: missing file"];
  }
  const lines = readFileSync(redirectsPath, "utf8").split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    const lineNo = i + 1;
    const trimmed = lines[i].trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const parts = trimmed.split(/\s+/);
    if (parts.length < 2) {
      errors.push(
        `public/_redirects:${lineNo}: malformed redirect rule "${trimmed}"`,
      );
      continue;
    }
    const [source, target] = parts;
    if (!source.startsWith("/")) {
      errors.push(
        `public/_redirects:${lineNo}: redirect source "${source}" must start with "/"`,
      );
    }
    if (target.startsWith("http://") || target.startsWith("https://")) continue;
    if (!target.startsWith("/")) {
      errors.push(
        `public/_redirects:${lineNo}: redirect target "${target}" must start with "/"`,
      );
      continue;
    }
    const normalized = normalizeSlug(target);
    if (!validSlugs.has(normalized)) {
      errors.push(
        `public/_redirects:${lineNo}: redirect target "${target}" does not match any doc slug`,
      );
    }
  }
  return errors;
}

const allFiles = collectDocFiles(docsRoot).sort();
if (allFiles.length === 0) {
  console.error("No docs found under docs/src/content/docs");
  process.exit(1);
}

const relFiles = allFiles.map((full) =>
  relative(docsRoot, full).split("\\").join("/"),
);
const validSlugs = new Set(relFiles.map(fileToSlug));

const allErrors = [];
for (const rel of relFiles) {
  const raw = readFileSync(join(docsRoot, rel), "utf8");
  allErrors.push(...checkFile(rel, raw, validSlugs));
}
allErrors.push(...checkSidebar(relFiles, validSlugs));
allErrors.push(...checkRedirects(validSlugs));

if (allErrors.length > 0) {
  for (const err of allErrors) console.error(err);
  console.error(`\nDocs check failed with ${allErrors.length} error(s).`);
  process.exit(1);
}

console.log(`Docs check passed (${relFiles.length} page(s) checked).`);

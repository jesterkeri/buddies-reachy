/**
 * P2.4 — Browser-side stack detection for the connected repo.
 *
 * On connectRepo, scan a small set of canonical manifests + config files via
 * the existing fetchFileContent (PAT stays in the browser per Phase 1 r1 M4
 * + P2.1). Parse each, normalize into a flat RepoStack snapshot, and POST it
 * to the backend (/api/tech-profile/update) where it merges into the user's
 * persistent profile.
 *
 * Honest scope (v1):
 *  - Big-four lockfiles: npm (package.json), Python (requirements.txt +
 *    pyproject.toml), Rust (Cargo.toml), Go (go.mod).
 *  - Small service set: vercel.json, supabase/, wrangler.toml, next.config.*,
 *    plus inferred services from npm package names.
 *  - NO README parsing (too noisy), NO transitive deps from lockfiles, NO
 *    inferred frameworks beyond what's directly declared.
 *
 * Parsers are deterministic + cap output size — never trust a manifest to be
 * benign (Codex P1 r1 prompt-injection lesson: dep names cross the model
 * boundary, so they're treated as untrusted DATA inside a fence on the
 * backend, but truncating here keeps the wire payload bounded).
 */

import { fetchFileContent, fetchDirectory } from './sessionProjectStore';

export interface DetectedDep {
  ecosystem: 'npm' | 'pypi' | 'crates' | 'gomod';
  name: string;
  version: string;          // best-effort; '' when only the manifest declares it without a version
}

export interface DetectedService {
  name: string;             // slug: 'vercel', 'supabase', 'cloudflare-workers', 'next', ...
  detectedVia: string;      // file or dep that surfaced it
  // Codex r1 m1 — evidence strength. 'config' = a deploy-config file is
  // present in the repo (vercel.json, supabase/, ...). 'dep' = the package
  // was found in a manifest but no config exists (weaker signal — npm:next
  // could be a dep used for static export, not a Vercel deploy).
  evidence: 'config' | 'dep';
}

export interface RepoStack {
  repoFullName: string;
  primaryLanguage: string;
  deps: DetectedDep[];
  services: DetectedService[];
  scannedAt: number;
}

// Hard caps to keep the wire payload + the model context bounded. Real-world
// monorepos can declare hundreds of direct deps; we ship the first MAX, log
// when truncated.
const MAX_DEPS = 300;
const MAX_SERVICES = 30;

// npm package -> service slug. Tightly scoped; we only map sdk-level packages
// that imply a deployed service (not utility libs). Each entry's value is the
// detectedVia text the backend will store.
const NPM_SERVICE_MAP: Record<string, { name: string; via: string }> = {
  '@supabase/supabase-js': { name: 'supabase', via: 'npm:@supabase/supabase-js' },
  '@supabase/ssr':         { name: 'supabase', via: 'npm:@supabase/ssr' },
  '@vercel/postgres':      { name: 'vercel-postgres', via: 'npm:@vercel/postgres' },
  '@vercel/blob':          { name: 'vercel-blob', via: 'npm:@vercel/blob' },
  '@vercel/kv':            { name: 'vercel-kv', via: 'npm:@vercel/kv' },
  '@stripe/stripe-js':     { name: 'stripe', via: 'npm:@stripe/stripe-js' },
  'stripe':                { name: 'stripe', via: 'npm:stripe' },
  '@clerk/nextjs':         { name: 'clerk', via: 'npm:@clerk/nextjs' },
  '@clerk/clerk-sdk-node': { name: 'clerk', via: 'npm:@clerk/clerk-sdk-node' },
  'next':                  { name: 'next', via: 'npm:next' },
  'nuxt':                  { name: 'nuxt', via: 'npm:nuxt' },
  '@magic-sdk/admin':      { name: 'magic', via: 'npm:@magic-sdk/admin' },
  'magic-sdk':             { name: 'magic', via: 'npm:magic-sdk' },
  '@auth0/auth0-react':    { name: 'auth0', via: 'npm:@auth0/auth0-react' },
  'firebase':              { name: 'firebase', via: 'npm:firebase' },
  'firebase-admin':        { name: 'firebase', via: 'npm:firebase-admin' },
  'mongodb':               { name: 'mongodb', via: 'npm:mongodb' },
  'redis':                 { name: 'redis', via: 'npm:redis' },
  'ioredis':               { name: 'redis', via: 'npm:ioredis' },
  'pg':                    { name: 'postgres', via: 'npm:pg' },
  'mysql2':                { name: 'mysql', via: 'npm:mysql2' },
  'drizzle-orm':           { name: 'drizzle', via: 'npm:drizzle-orm' },
  'prisma':                { name: 'prisma', via: 'npm:prisma' },
  '@prisma/client':        { name: 'prisma', via: 'npm:@prisma/client' },
};

// pypi package -> service slug. Same scope discipline as npm.
const PYPI_SERVICE_MAP: Record<string, { name: string; via: string }> = {
  'supabase':         { name: 'supabase', via: 'pypi:supabase' },
  'stripe':           { name: 'stripe', via: 'pypi:stripe' },
  'fastapi':          { name: 'fastapi', via: 'pypi:fastapi' },
  'django':           { name: 'django', via: 'pypi:django' },
  'flask':            { name: 'flask', via: 'pypi:flask' },
  'firebase-admin':   { name: 'firebase', via: 'pypi:firebase-admin' },
  'pymongo':          { name: 'mongodb', via: 'pypi:pymongo' },
  'redis':            { name: 'redis', via: 'pypi:redis' },
  'psycopg2':         { name: 'postgres', via: 'pypi:psycopg2' },
  'psycopg2-binary':  { name: 'postgres', via: 'pypi:psycopg2-binary' },
  'sqlalchemy':       { name: 'sqlalchemy', via: 'pypi:sqlalchemy' },
};

// Service config-file detectors. Each entry tries one path and, if it exists,
// claims the service. fetchFileContent returns '' on miss, so empty == absent.
const CONFIG_DETECTORS: Array<{
  paths: string[];
  service: string;
  via: string;
}> = [
  { paths: ['vercel.json'],                              service: 'vercel',              via: 'vercel.json' },
  { paths: ['netlify.toml'],                             service: 'netlify',             via: 'netlify.toml' },
  { paths: ['wrangler.toml'],                            service: 'cloudflare-workers',  via: 'wrangler.toml' },
  { paths: ['fly.toml'],                                 service: 'fly',                 via: 'fly.toml' },
  { paths: ['firebase.json'],                            service: 'firebase',            via: 'firebase.json' },
  { paths: ['next.config.js', 'next.config.mjs', 'next.config.ts'], service: 'next',     via: 'next.config' },
  { paths: ['nuxt.config.ts', 'nuxt.config.js'],         service: 'nuxt',                via: 'nuxt.config' },
  { paths: ['svelte.config.js'],                         service: 'sveltekit',           via: 'svelte.config' },
];

// ── Parsers ──────────────────────────────────────────────────────────────

/** package.json — top-level `dependencies` + `devDependencies` only (not the
 *  lockfile transitive graph). Versions are the declared range string. */
export function parsePackageJson(text: string): DetectedDep[] {
  if (!text) return [];
  let obj: any;
  try { obj = JSON.parse(text); } catch { return []; }
  const out: DetectedDep[] = [];
  const merge = (block: any) => {
    if (!block || typeof block !== 'object') return;
    for (const [name, version] of Object.entries(block)) {
      if (typeof name !== 'string' || !name) continue;
      const v = typeof version === 'string' ? version : '';
      out.push({ ecosystem: 'npm', name: name.slice(0, 160), version: v.slice(0, 64) });
    }
  };
  merge(obj.dependencies);
  merge(obj.devDependencies);
  return out;
}

/** requirements.txt — one dep per line, comments + extras ignored. Picks up
 *  the version pin (==, >=, ~=) if present. */
export function parseRequirementsTxt(text: string): DetectedDep[] {
  if (!text) return [];
  const out: DetectedDep[] = [];
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.split('#')[0].trim();
    if (!line || line.startsWith('-')) continue;
    const m = line.match(/^([A-Za-z0-9._-]+)\s*(?:\[[^\]]*\])?\s*((?:==|>=|<=|~=|>|<|!=)\s*[A-Za-z0-9.\-_+]+)?/);
    if (!m) continue;
    const name = m[1];
    const version = (m[2] || '').replace(/\s+/g, '');
    out.push({ ecosystem: 'pypi', name: name.slice(0, 160), version: version.slice(0, 64) });
  }
  return out;
}

/** Walk a TOML-ish text by sections. Returns { header, body } for each
 *  `[section.name]` we encounter, where body is the text between this header
 *  and the next one. Comments + leading whitespace are tolerated. Strings
 *  containing `[` are NOT special-cased — pyproject.toml in the wild keeps
 *  arrays inline with sections, so this scanner is good enough for our
 *  detector use case (we never need to round-trip the file). */
function walkTomlSections(text: string): Array<{ header: string; body: string }> {
  const out: Array<{ header: string; body: string }> = [];
  const lines = text.split(/\r?\n/);
  let currentHeader = '';
  let currentBody: string[] = [];
  const flush = () => {
    if (currentHeader) out.push({ header: currentHeader, body: currentBody.join('\n') });
    currentBody = [];
  };
  for (const raw of lines) {
    const trimmed = raw.trim();
    // Section header: ^\[...]$ — array-of-tables `[[x]]` flushes the same way.
    const m = trimmed.match(/^\[\[?([A-Za-z0-9._\-]+)\]?\]$/);
    if (m) {
      flush();
      currentHeader = m[1];
      continue;
    }
    currentBody.push(raw);
  }
  flush();
  return out;
}

/** Extract the body of an inline TOML array starting at the first `[` after
 *  `startIdx`, respecting quoted strings so a `]` inside a literal (PEP 508
 *  extras like `"uvicorn[standard]"`) doesn't prematurely close the array.
 *  Codex r2 m2 — the previous non-greedy regex stopped at the first `]` and
 *  could silently drop the rest of the array. Returns null if no balanced
 *  `[` ... `]` can be located. */
function extractArrayBody(text: string, startIdx: number): string | null {
  const open = text.indexOf('[', startIdx);
  if (open < 0) return null;
  let depth = 1;
  let inStr: '"' | "'" | null = null;
  let escape = false;
  for (let i = open + 1; i < text.length; i++) {
    const c = text[i];
    if (escape) { escape = false; continue; }
    if (inStr) {
      if (c === '\\') { escape = true; continue; }
      if (c === inStr) inStr = null;
      continue;
    }
    if (c === '"' || c === "'") { inStr = c; continue; }
    if (c === '[') depth++;
    else if (c === ']') {
      depth--;
      if (depth === 0) return text.slice(open + 1, i);
    }
  }
  return null;
}

/** Parse a PEP 508 array body — text between `[` and `]` of a dependencies
 *  array. Returns one DetectedDep per quoted item. */
function parsePepArrayBody(body: string): DetectedDep[] {
  const out: DetectedDep[] = [];
  for (const m of body.matchAll(/"([^"]+)"|'([^']+)'/g)) {
    const item = (m[1] || m[2] || '').trim();
    const dep = item.match(/^([A-Za-z0-9._-]+)\s*(?:\[[^\]]*\])?\s*((?:==|>=|<=|~=|>|<|!=)\s*[A-Za-z0-9.\-_+]+)?/);
    if (dep) {
      out.push({
        ecosystem: 'pypi',
        name: dep[1].slice(0, 160),
        version: (dep[2] || '').replace(/\s+/g, '').slice(0, 64),
      });
    }
  }
  return out;
}

/** pyproject.toml — pulls from `[project] dependencies`, `[project.optional-
 *  dependencies] *`, and `[tool.poetry.dependencies]`. Codex r1 m2 — the
 *  previous parser matched the FIRST `dependencies = [...]` anywhere in
 *  the file regardless of section, which both missed alt sections and
 *  picked up unrelated arrays. This walker scopes per section. */
export function parsePyprojectToml(text: string): DetectedDep[] {
  if (!text) return [];
  const out: DetectedDep[] = [];
  const sections = walkTomlSections(text);

  for (const sec of sections) {
    // [project] dependencies = [ "..." ]  (PEP 621)
    if (sec.header === 'project') {
      const headerMatch = sec.body.match(/(?:^|\n)\s*dependencies\s*=\s*/);
      if (headerMatch) {
        const body = extractArrayBody(sec.body, headerMatch.index! + headerMatch[0].length);
        if (body !== null) out.push(...parsePepArrayBody(body));
      }
      continue;
    }
    // [project.optional-dependencies] dev = [ "..." ], test = [ "..." ]
    if (sec.header === 'project.optional-dependencies') {
      const headerRe = /(?:^|\n)\s*[A-Za-z0-9_\-]+\s*=\s*/g;
      let m: RegExpExecArray | null;
      while ((m = headerRe.exec(sec.body)) !== null) {
        const body = extractArrayBody(sec.body, m.index + m[0].length);
        if (body !== null) out.push(...parsePepArrayBody(body));
      }
      continue;
    }
    // [tool.poetry.dependencies] (TOML table — `name = "version"` lines)
    if (sec.header === 'tool.poetry.dependencies') {
      for (const line of sec.body.split(/\r?\n/)) {
        const m = line.match(/^\s*([A-Za-z0-9._-]+)\s*=\s*(?:"([^"]+)"|'([^']+)'|\{[^}]*?version\s*=\s*"([^"]+)"[^}]*\})/);
        if (!m) continue;
        const name = m[1];
        if (name === 'python') continue;  // ecosystem version pin, not a dep
        const version = m[2] || m[3] || m[4] || '';
        out.push({ ecosystem: 'pypi', name: name.slice(0, 160), version: version.slice(0, 64) });
      }
    }
  }

  return out;
}

/** Cargo.toml — `[dependencies]` table, regex-based. Skips dev-deps for v1. */
export function parseCargoToml(text: string): DetectedDep[] {
  if (!text) return [];
  const out: DetectedDep[] = [];
  const start = text.indexOf('[dependencies]');
  if (start < 0) return out;
  const tail = text.slice(start);
  const stop = tail.search(/\n\[(?!dependencies\])/);
  const block = stop >= 0 ? tail.slice(0, stop) : tail;
  for (const line of block.split(/\r?\n/)) {
    // serde = "1.0"
    // tokio = { version = "1.30", features = ["full"] }
    const m = line.match(/^\s*([A-Za-z0-9._-]+)\s*=\s*(?:"([^"]+)"|\{[^}]*?version\s*=\s*"([^"]+)"[^}]*\})/);
    if (!m) continue;
    out.push({
      ecosystem: 'crates',
      name: m[1].slice(0, 160),
      version: (m[2] || m[3] || '').slice(0, 64),
    });
  }
  return out;
}

/** go.mod — `require` block + bare `require` lines. */
export function parseGoMod(text: string): DetectedDep[] {
  if (!text) return [];
  const out: DetectedDep[] = [];
  // require (
  //   github.com/foo/bar v1.2.3
  //   ...
  // )
  for (const block of text.matchAll(/require\s*\(([\s\S]*?)\)/g)) {
    for (const line of block[1].split(/\r?\n/)) {
      const m = line.trim().match(/^([\w./\-]+)\s+(v[\w.+\-]+)/);
      if (m) out.push({ ecosystem: 'gomod', name: m[1].slice(0, 160), version: m[2].slice(0, 64) });
    }
  }
  // bare lines: `require github.com/foo/bar v1.2.3`
  for (const m of text.matchAll(/^\s*require\s+([\w./\-]+)\s+(v[\w.+\-]+)/gm)) {
    out.push({ ecosystem: 'gomod', name: m[1].slice(0, 160), version: m[2].slice(0, 64) });
  }
  return out;
}

// ── Service inference ────────────────────────────────────────────────────

function inferServicesFromDeps(deps: DetectedDep[]): DetectedService[] {
  const found = new Map<string, DetectedService>();
  for (const d of deps) {
    const map = d.ecosystem === 'npm' ? NPM_SERVICE_MAP
              : d.ecosystem === 'pypi' ? PYPI_SERVICE_MAP
              : null;
    if (!map) continue;
    const hit = map[d.name];
    // Dep-only inference is WEAKER evidence — record as 'dep' so Hawk/Radar's
    // prompt can hedge: "you import @supabase/supabase-js" != "you deploy on
    // Supabase." A config-file detector (below) can upgrade this to 'config'.
    if (hit && !found.has(hit.name)) {
      found.set(hit.name, { name: hit.name, detectedVia: hit.via, evidence: 'dep' });
    }
  }
  return Array.from(found.values());
}

async function detectServicesFromConfigs(): Promise<DetectedService[]> {
  const found = new Map<string, DetectedService>();
  // Probe each detector in parallel. fetchFileContent returns '' for missing
  // paths, so a successful fetch with any body is the positive signal.
  await Promise.all(CONFIG_DETECTORS.map(async (det) => {
    for (const path of det.paths) {
      try {
        const content = await fetchFileContent(path);
        if (content && content.length > 0) {
          found.set(det.service, { name: det.service, detectedVia: det.via, evidence: 'config' });
          return;
        }
      } catch { /* ignore missing files */ }
    }
  }));
  // supabase/ folder — directory check, not a file fetch
  try {
    const supa = await fetchDirectory('supabase');
    if (supa && supa.length > 0) {
      found.set('supabase', { name: 'supabase', detectedVia: 'supabase/', evidence: 'config' });
    }
  } catch { /* not a supabase project */ }
  return Array.from(found.values());
}

// ── Public entry point ───────────────────────────────────────────────────

/** Scan the connected repo and return a normalized snapshot. The caller (the
 *  connectRepo path in sessionProjectStore) decides what to do with it
 *  (typically POST to /api/tech-profile/update). Failures in any one parser
 *  are isolated: a malformed package.json doesn't block Cargo.toml detection. */
export async function detectStack(repoFullName: string, primaryLanguage: string): Promise<RepoStack> {
  // Fetch the manifests in parallel; each .catch() returns '' so a missing or
  // private file never crashes the scan.
  const [
    pkgJson, reqTxt, pyproject, cargo, gomod,
  ] = await Promise.all([
    fetchFileContent('package.json').catch(() => ''),
    fetchFileContent('requirements.txt').catch(() => ''),
    fetchFileContent('pyproject.toml').catch(() => ''),
    fetchFileContent('Cargo.toml').catch(() => ''),
    fetchFileContent('go.mod').catch(() => ''),
  ]);

  // Parsers each return [] on failure (also caught here as a belt+braces).
  let deps: DetectedDep[] = [];
  try { deps = deps.concat(parsePackageJson(pkgJson)); } catch { /* skip */ }
  try { deps = deps.concat(parseRequirementsTxt(reqTxt)); } catch { /* skip */ }
  try { deps = deps.concat(parsePyprojectToml(pyproject)); } catch { /* skip */ }
  try { deps = deps.concat(parseCargoToml(cargo)); } catch { /* skip */ }
  try { deps = deps.concat(parseGoMod(gomod)); } catch { /* skip */ }

  // Dedup by (ecosystem, name) — keep the first version seen (manifests are
  // authoritative; transitive duplicates aren't relevant here).
  const seen = new Set<string>();
  const dedup: DetectedDep[] = [];
  for (const d of deps) {
    const key = `${d.ecosystem}:${d.name}`;
    if (seen.has(key)) continue;
    seen.add(key);
    dedup.push(d);
    if (dedup.length >= MAX_DEPS) break;
  }

  // Services: from npm/pypi package names PLUS config-file probes.
  const inferredServices = inferServicesFromDeps(dedup);
  const configServices = await detectServicesFromConfigs();
  const svcMap = new Map<string, DetectedService>();
  for (const s of [...configServices, ...inferredServices]) {
    if (!svcMap.has(s.name)) svcMap.set(s.name, s);
  }
  const services = Array.from(svcMap.values()).slice(0, MAX_SERVICES);

  return {
    repoFullName,
    primaryLanguage,
    deps: dedup,
    services,
    scannedAt: Date.now(),
  };
}

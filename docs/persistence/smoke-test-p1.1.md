# P1.1 — 0G Storage SDK Smoke Test (Joshua's terminal)

**Gating step for Phase 1 persistence.** This answers the questions in plan §14
that decide:
- whether the rebuild path can rely on `list?prefix=...`
- whether "true forget" UX wording can say "deleted" or only "removed from active memory"
- empirical latency + cost numbers for §13 acceptance gates

Run in `C:\Users\hr\My VS code\buddies-reachy\` (or anywhere with Node 20+).

## 1. Find the SDK

The 0G Storage ecosystem has multiple entry points; the hackathon repo's docs
treat Storage as a stretch goal without code. The candidates, in order of
likelihood:

- `@0glabs/0g-storage-client` (Node, primary)
- `@0glabs/0g-ts-sdk` (TS, may cover storage)
- `0g-storage-cli` (CLI binary distributed with the kit)
- HTTP REST against an indexer node (e.g. `https://indexer-storage-testnet-turbo.0g.ai/`)

Steps:
```powershell
npm view @0glabs/0g-storage-client version
npm view @0glabs/0g-ts-sdk version
# also try the GitHub releases page: github.com/0glabs/0g-storage-client
```

Report back: package name + version that exists today, and the README's stated
public-facing API surface (put / get / delete / list).

## 2. Smoke-test script template

Below is a Node script skeleton. **Fill in `<...>` with whatever the SDK requires** (RPC URL, indexer URL, private key for upload signing) — Claude won't need to read your secrets, just the script's output.

`smoke.mjs`:
```javascript
import { ZgFile, Indexer } from '@0glabs/0g-storage-client'; // ADJUST per SDK name
import { ethers } from 'ethers';
import { promises as fs } from 'node:fs';
import crypto from 'node:crypto';

const RPC = process.env.OG_RPC_URL;              // 0G chain RPC
const INDEXER = process.env.OG_INDEXER_URL;      // 0G Storage indexer
const PK = process.env.OG_PRIVATE_KEY;           // signing key for uploads

const provider = new ethers.JsonRpcProvider(RPC);
const signer = new ethers.Wallet(PK, provider);
const indexer = new Indexer(INDEXER);

const log = (label, v) => console.log(`[${label}]`, v);

// ── helpers ──
const makeBlob = (sizeBytes) =>
  Buffer.concat([Buffer.from('BUDDIES-SMOKE-'), crypto.randomBytes(sizeBytes)]);

async function timed(label, fn) {
  const t0 = performance.now();
  try { const r = await fn(); const dt = performance.now() - t0; log(label, `${dt.toFixed(0)}ms ok`); return r; }
  catch (e) { const dt = performance.now() - t0; log(label, `${dt.toFixed(0)}ms FAIL: ${e?.message || e}`); throw e; }
}

// ── Q1: write a 50KB blob ──
const data = makeBlob(50 * 1024);
const tmp = './_smoke_50k.bin';
await fs.writeFile(tmp, data);
const file = await ZgFile.fromFilePath(tmp);

let root;
await timed('Q1.put', async () => {
  const [tx, err] = await indexer.upload(file, RPC, signer);
  if (err) throw err;
  root = tx.root;
});
log('root_hash', root);

// ── Q2: read it back ──
await timed('Q2.get', async () => {
  const buf = await indexer.download(root);
  if (!buf || buf.length !== data.length) throw new Error('size mismatch');
});

// ── Q3: list by prefix (if supported) ──
// Many storage SDKs use a flat content-addressed model without prefix listing.
// Report whether this exists at all.
try {
  await timed('Q3.list', async () => {
    // ADJUST: some SDKs only support listing by indexer index, not by key prefix
    const list = await indexer.list?.({ prefix: 'BUDDIES-SMOKE-' });
    log('list_count', list?.length ?? 'unsupported');
  });
} catch (e) { log('Q3.list', 'NOT SUPPORTED: ' + e.message); }

// ── Q4: delete vs unpin ──
try {
  await timed('Q4.delete', async () => {
    // ADJUST: SDKs differ — some have remove/unpin, some have nothing.
    await indexer.delete?.(root);
  });
  await timed('Q4.delete-verify-head', async () => {
    const exists = await indexer.head?.(root);
    log('after_delete_head', exists ? 'STILL EXISTS (unpin only)' : '404 (real delete)');
  });
} catch (e) { log('Q4.delete', 'NOT SUPPORTED: ' + e.message); }

// ── Q5: latency for 100 cycles ──
const cycle_n = 100;
const t0 = performance.now();
for (let i = 0; i < cycle_n; i++) {
  const small = makeBlob(4 * 1024); // small payloads
  const sf = `./_smoke_cyc_${i}.bin`;
  await fs.writeFile(sf, small);
  const f = await ZgFile.fromFilePath(sf);
  const [tx] = await indexer.upload(f, RPC, signer);
  await indexer.download(tx.root);
  await fs.unlink(sf);
}
log(`Q5.${cycle_n}_cycles`, `${(performance.now() - t0 / 1000).toFixed(1)}s total`);
```

Run:
```powershell
$env:OG_RPC_URL = "https://evmrpc-testnet.0g.ai"   # confirm with the storage docs
$env:OG_INDEXER_URL = "https://indexer-storage-testnet-turbo.0g.ai"
$env:OG_PRIVATE_KEY = "<your testnet/dev key for signing storage tx>"
node smoke.mjs
```

## 3. What to report back to Claude

Just paste the script's `[label] ...` log lines and answer:

| # | Question | Answer |
|---|---|---|
| Q1 | put 50KB latency? | `<ms>` |
| Q2 | get 50KB latency? | `<ms>` |
| Q3 | does `list({prefix:})` exist? | yes/no + alternative if no |
| Q4 | delete: real delete or unpin only? head returns 404 or still exists? | `<answer>` |
| Q5 | 100-cycle put+get total time? | `<seconds>` |
| Q6 | per-MB upload cost in 0G (from explorer / receipt)? | `<value>` |
| Q7 | concurrency: 5 parallel uploads from the same key — any error? | yes/no |
| Q8 | object metadata: can we attach `session_id` as a tag on the put? | yes/no |
| Q9 | size limits: largest object the SDK accepts in one put? | `<bytes>` |
| Q10 | auth: per-call signature? cost of signing? | `<answer>` |

## 4. Outcomes that change the plan

- **Q3 (list/prefix) = NO** → rebuild from object listing is unreliable; we keep the local journal as the sole source of truth and use the remote tombstone only for cross-device "fresh laptop" sync. Plan §6.3 already handles this — just confirms which side of the fork.
- **Q4 = unpin only** → §4.2 honest UX wording stays as written.
- **Q4 = real delete** → §4.2 wording can simplify to "Deleted from storage."
- **Q5 + Q6** → drive the §13 cost/latency acceptance numbers.

Paste the results into the chat and I'll update plan §4.2 / §6.3 / §13 to reflect reality, then we proceed with P1.4/P1.5 against the right primitives.

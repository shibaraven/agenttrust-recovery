import { readFileSync, writeFileSync, readdirSync } from "node:fs";
import { createHash } from "node:crypto";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { syncRuntime, POLICY_VERSION } from "./runtime-policy.mjs";
const root = fileURLToPath(new URL("../", import.meta.url));
const hash = data => createHash("sha256").update(data).digest("hex");
// Normalize text line endings so a Windows checkout and Linux CI have the same lock.
const fileHash = path => hash(readFileSync(join(root, path), "utf8").replace(/\r\n/g, "\n"));
const walk = path => readdirSync(join(root, path), { withFileTypes: true }).flatMap(e =>
  e.isDirectory() ? walk(path + "/" + e.name) : [path + "/" + e.name]).sort();
const lockPath = join(root, "compatibility.lock.json");
const lock = JSON.parse(readFileSync(lockPath));
syncRuntime(true);
const computed = {
  hash_algorithm: "sha256-utf8-lf",
  upstream_runtime_files: Object.fromEntries(walk("third_party/agentify-website/runtime").map(p => [p, fileHash(p)])),
  served_runtime_files: Object.fromEntries(walk("apps/agenttrust-web/public/agents/runtime").map(p => [p, fileHash(p)])),
  runtime_extension: { version: POLICY_VERSION, file: "scripts/runtime-policy.mjs", sha256: fileHash("scripts/runtime-policy.mjs") },
  lockfiles: Object.fromEntries([
    "services/agenttrust-api/requirements.lock", "tests/requirements.lock", "apps/agenttrust-web/package-lock.json",
  ].map(p => [p, fileHash(p)])),
  contracts: Object.fromEntries(walk("packages/contracts/schemas").map(p => [p, fileHash(p)])),
};
if (process.argv.includes("--write")) {
  delete lock.runtime_copies_match;
  lock.runtime_source_unchanged = true;
  lock.served_runtime = "Pinned upstream plus reproducible per-agent allowlist extension; both served copies checked.";
  Object.assign(lock, computed);
  writeFileSync(lockPath, JSON.stringify(lock, null, 2) + "\n");
} else {
  for (const [key, value] of Object.entries(computed)) {
    if (JSON.stringify(lock[key]) !== JSON.stringify(value)) throw new Error("Compatibility lock stale: " + key);
  }
}
console.log("Compatibility hashes and both served runtime copies verified.");

#!/usr/bin/env node
// Generates the deployment-specific HOCON and manifests for both origins, then builds and
// validates them with the pinned official agentify-website build_network.mjs.
//
//   node scripts/build-agents.mjs --site-origin https://agenttrust.example \
//        --peer-origin https://directory.agenttrust.example [--check]
//
// Defaults are the local development origins (two host names so cookies stay apart).
import { spawnSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { syncRuntime } from "./runtime-policy.mjs";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const BUILD = join(ROOT, "third_party/agentify-website/scripts/build_network.mjs");

function arg(name, fallback) {
  const i = process.argv.indexOf(name);
  return i >= 0 ? process.argv[i + 1] : fallback;
}

const siteOrigin = new URL(arg("--site-origin", "http://127.0.0.1:8700")).origin;
const peerOrigin = new URL(arg("--peer-origin", "http://localhost:8701")).origin;
const check = process.argv.includes("--check");
syncRuntime(check);

const sites = [
  {
    dir: join(ROOT, "apps/agenttrust-web/public/agents"),
    src: join(ROOT, "apps/agenttrust-web/agents-src"),
    network: "agenttrust_recovery",
    replacements: { __PEER_NETWORK_URL__: `${peerOrigin}/consumables_directory`, __PEER_ORIGIN__: peerOrigin },
  },
  {
    dir: join(ROOT, "apps/agenttrust-peer/site"),
    src: join(ROOT, "apps/agenttrust-peer/agents-src"),
    network: "consumables_directory",
    replacements: { __CALLER_ORIGIN__: siteOrigin },
  },
];

function fill(text, replacements) {
  let out = text;
  for (const [k, v] of Object.entries(replacements)) out = out.split(k).join(v);
  if (/__[A-Z_]+__/.test(out)) throw new Error(`unreplaced placeholder in ${out.match(/__[A-Z_]+__/)[0]}`);
  return out;
}

let failed = false;
for (const site of sites) {
  const hocon = join(site.dir, `${site.network}.hocon`);
  const manifest = join(site.dir, "agent-manifest.json");
  if (!check) {
    writeFileSync(hocon, fill(readFileSync(join(site.src, `${site.network}.hocon.tmpl`), "utf8"), site.replacements));
    writeFileSync(manifest, fill(readFileSync(join(site.src, "agent-manifest.tmpl.json"), "utf8"), site.replacements));
  } else {
    for (const [generated, template] of [
      [hocon, join(site.src, `${site.network}.hocon.tmpl`)],
      [manifest, join(site.src, "agent-manifest.tmpl.json")],
    ]) {
      const expected = fill(readFileSync(template, "utf8"), site.replacements).replace(/\r\n/g, "\n");
      if (readFileSync(generated, "utf8").replace(/\r\n/g, "\n") !== expected) {
        throw new Error("Stale deployment template output: " + generated);
      }
    }
  }
  const args = [BUILD, hocon, "--manifest", manifest];
  if (check) args.push("--check");
  const r = spawnSync(process.execPath, args, { stdio: "inherit" });
  if (r.status !== 0) failed = true;
}
console.log(`site origin ${siteOrigin}, peer origin ${peerOrigin}`);
process.exit(failed ? 1 : 0);

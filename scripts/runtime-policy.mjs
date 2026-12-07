// Reproducible host extension. The upstream source in third_party stays unchanged.
import { readFileSync, writeFileSync, mkdirSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
export const POLICY_VERSION = "agenttrust-agent-permissions-1";
const source = join(root, "third_party/agentify-website/runtime");
const destinations = [
  "apps/agenttrust-web/public/agents/runtime",
  "apps/agenttrust-peer/site/runtime",
];

export function patchRunner(original) {
  let result = original;
  function replace(from, to) {
    if (!result.includes(from) || result.indexOf(from) !== result.lastIndexOf(from)) {
      throw new Error("Pinned runner changed: cannot apply " + POLICY_VERSION);
    }
    result = result.replace(from, to);
  }
  replace("export function websiteToolRefusal(ctx, action) {",
    'export function agentActionAllowed(ctx, action) {\n' +
    '  const permissions = ctx.manifest?.actions?.agentPermissions;\n' +
    '  if (permissions === undefined) return true;\n' +
    '  const allowed = permissions?.[ctx.activeAgent];\n' +
    '  return Array.isArray(allowed) && allowed.includes(action.name);\n' +
    '}\n\nexport function websiteToolRefusal(ctx, action) {\n' +
    '  if (action && !agentActionAllowed(ctx, action)) return "not permitted for this agent";');
  replace("export async function buildToolTable(ctx, spec, chain, parentSpan) {",
    "export async function buildToolTable(ctx, spec, chain, parentSpan) {\n" +
    "  ctx = { ...ctx, activeAgent: spec.name };");
  replace("export async function runAgent(ctx, agentName, userText, parentSpan, chain) {",
    "export async function runAgent(ctx, agentName, userText, parentSpan, chain) {\n" +
    "  ctx = { ...ctx, activeAgent: agentName };");
  // Filter presentation bindings too: hiding a tool alone is not a permission boundary.
  replace("const catalog = ctx.actions?.catalog({ base: ctx.baseOrigin, network: ctx.network.name }) || [];",
    "const catalog = (ctx.actions?.catalog({ base: ctx.baseOrigin, network: ctx.network.name }) || [])\n" +
    "    .filter(action => agentActionAllowed(ctx, action));");
  return result;
}

function files(dir, prefix = "") {
  return readdirSync(dir, { withFileTypes: true }).flatMap(e =>
    e.isDirectory() ? files(join(dir, e.name), prefix + e.name + "/") : [prefix + e.name]).sort();
}
export function syncRuntime(check = false) {
  const hashes = {};
  for (const relative of files(source)) {
    const bytes = relative === "runner.js"
      ? Buffer.from(patchRunner(readFileSync(join(source, relative), "utf8").replace(/\r\n/g, "\n")))
      : readFileSync(join(source, relative));
    hashes[relative] = createHash("sha256").update(bytes).digest("hex");
    for (const destination of destinations) {
      const target = join(root, destination, relative);
      if (check) {
        if (!readFileSync(target).equals(bytes)) throw new Error("Stale runtime: " + target);
      } else {
        mkdirSync(dirname(target), { recursive: true });
        writeFileSync(target, bytes);
      }
    }
  }
  return hashes;
}
if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  syncRuntime(process.argv.includes("--check"));
  console.log(POLICY_VERSION + ": runtime copies verified");
}

// The directory page's own read action (local-only website_* tool for this site's agent).
import { DIRECTORY, lookup } from "./js/directory-data.js";

export function registerActions(actions) {
  actions.register({
    name: "get_reference",
    description: "Read the public reference entry (specification, replacement interval, storage) for one item_id. Changes nothing. Call it before answering about an item.",
    effect: "read",
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["item_id"],
      properties: {
        item_id: { type: "string", enum: DIRECTORY.map(e => e.item_id), description: "The item_id the caller asked about." },
      },
    },
    execute: args => lookup(args.item_id),
  });
}

// Shared with other agent sites through the action bridge (hidden frame on this origin).
// The only shared action is a read of public reference data, so every site may call it.
import { DIRECTORY, lookup } from "../js/directory-data.js";

export function registerActions(actions) {
  actions.register({
    name: "get_reference",
    description: "Read the public reference entry (specification, replacement interval, storage) for one item_id. Changes nothing. Call it before answering about an item.",
    effect: "read",
    availability: "bridge",
    // Public page data only: confirmed by the site owner for every caller.
    callerOrigins: ["*"],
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

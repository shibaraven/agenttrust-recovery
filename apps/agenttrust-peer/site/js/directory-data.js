// Public, synthetic reference data for the Consumables Directory demo site.
// Shown on the page and shared read-only with any agent site. No prices, no orders,
// no personal data.
export const DIRECTORY = Object.freeze([
  {
    item_id: "FILTER-01",
    name: "HEPA filter cartridge (synthetic)",
    specification: "H13 class, 292 x 592 x 48 mm frame",
    replacement_interval: "Every 6 months, or when differential pressure exceeds 250 Pa",
    storage: "Keep sealed, dry, below 40 °C",
  },
  {
    item_id: "GLOVE-02",
    name: "Nitrile gloves, box of 100 (synthetic)",
    specification: "Powder-free, 0.10 mm, sizes S–XL",
    replacement_interval: "Single use",
    storage: "Away from direct sunlight; use within 3 years",
  },
  {
    item_id: "LABEL-03",
    name: "Thermal shipping labels, roll (synthetic)",
    specification: "100 x 150 mm direct thermal, 500 labels per roll",
    replacement_interval: "As consumed; print-head cleaning every 5 rolls",
    storage: "Below 25 °C, 40–60 % relative humidity",
  },
  {
    item_id: "TAPE-04",
    name: "Packing tape 48 mm, 6 rolls (synthetic)",
    specification: "Polypropylene, 50 µm, acrylic adhesive",
    replacement_interval: "As consumed",
    storage: "Room temperature; avoid dust on the roll edges",
  },
]);

export function lookup(itemId) {
  const entry = DIRECTORY.find(e => e.item_id === itemId);
  return entry
    ? { ok: true, ...entry, source: "Consumables Directory (synthetic public reference data)" }
    : { ok: false, reason: `No reference entry for ${itemId}.`, known_item_ids: DIRECTORY.map(e => e.item_id) };
}

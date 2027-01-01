/** `unconfigured` becomes `local` with the first spool. */
export type InventorySource = "local" | "unconfigured" | "spoolman";

export interface SpoolSpecifications {
  diameter_mm: number | null;
  density_g_cm3: number | null;
  price: number | null;
  purchased_on: string | null;
  opened_on: string | null;
  lot: string | null;
  notes: string | null;
  extra: Record<string, string>;
}

export interface SpoolDetails {
  specifications?: SpoolSpecifications | null;
  name: string;
  material: string;
  color_hex: string | null;
  vendor: string | null;
  location: string | null;
  tare_g: number | null;
}

export interface SpoolOpening extends SpoolDetails {
  initial_g: number;
  remaining_g: number;
}

export interface Spool extends SpoolOpening {
  remaining_m: number | null;
  label_ref: string;
  id: number;
  revision: number;
  archived: boolean;
}

export interface Inventory {
  source: InventorySource;
  spools: Spool[];
}

/** `gross` includes the empty spool, `net` is filament alone and `adjust` is a signed change. */
export type SpoolReadingKind = "gross" | "net" | "adjust";

export interface SpoolReading {
  kind: SpoolReadingKind;
  grams: number;
  reason: string;
}

export interface SpoolMovement {
  id: number;
  kind: "opening" | SpoolReadingKind;
  delta_g: number;
  balance_g: number;
  reason: string;
  created_at: string;
}

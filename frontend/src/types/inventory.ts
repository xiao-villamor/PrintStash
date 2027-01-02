/** `unconfigured` becomes `local` with the first spool. */
export type InventorySource = "local" | "unconfigured" | "spoolman";

export type CustomFieldType = "number" | "boolean" | "date";

export interface CustomFields {
  extra_types?: Record<string, CustomFieldType>;
  extra: Record<string, string>;
}

export interface SpoolSpecifications extends CustomFields {
  product_id?: string | null;
  diameter_mm: number | null;
  density_g_cm3: number | null;
  price: number | null;
  purchased_on: string | null;
  opened_on: string | null;
  lot: string | null;
  notes: string | null;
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
  pending_nfc_uid?: string;
  nfc_uid?: string;
  in_progress_g?: number | null;
  remaining_m: number | null;
  label_ref: string;
  id: number;
  revision: number;
  archived: boolean;
}

export interface ManufacturerDetails {
  custom_fields?: CustomFields | null;
  name: string;
  tare_g: number | null;
  notes: string | null;
}

export interface Manufacturer extends ManufacturerDetails {
  id: string;
  revision: number;
}

export interface FieldDefinition {
  id: string;
  name: string;
  kind: CustomFieldType | "text";
}

export interface Inventory {
  field_definitions?: FieldDefinition[];
  manufacturers?: Manufacturer[];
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

export interface CatalogProduct {
  id: string;
  name: string;
  material: string;
  vendor: string;
  diameter_mm: number;
  density_g_cm3: number;
  initial_g: number;
  tare_g: number | null;
  colors: [string, ...string[]];
  spool_type: "plastic" | "cardboard" | "metal" | null;
  extruder_temp: number | null;
  bed_temp: number | null;
  finish: "glossy" | "matte" | null;
}

export interface CatalogPage {
  total: number;
  products: CatalogProduct[];
}

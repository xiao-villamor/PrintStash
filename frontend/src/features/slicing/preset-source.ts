export const maxPresetBytes = 64 * 1024;
export const maxPresetName = 80;

export type PresetFailure =
  | "presetSize"
  | "presetInvalid"
  | "presetUnsafe"
  | "presetParent"
  | "presetUnsupported"
  | "presetNameInvalid"
  | "presetDuplicate"
  | "presetConflict"
  | "presetFull"
  | "presetStorage"
  | "presetDamaged";

export class PresetError extends Error {
  readonly code: PresetFailure;
  constructor(code: PresetFailure) {
    super(code);
    this.code = code;
  }
}

export type PresetValue = string | number | boolean | null | PresetValue[] | PresetDocument;
export interface PresetDocument {
  [key: string]: PresetValue;
}

export function presetRecord(value: PresetValue): value is PresetDocument {
  return value instanceof Object && !Array.isArray(value);
}

const reserved =
  /gcode|post_?process|script(?!ion)|executable|command|file_?path|_path|(?:^|_)file_?name|print_host|api_key|url|uri$/i;
const unsafeText = /[\\/<>\p{Cc}\p{Cf}]|(?:file|javascript|data):|\$\(|\$\{/iu;

export function presetName(value: string) {
  const name = value.trim().normalize("NFC");
  if (
    !name ||
    name.length > maxPresetName ||
    unsafeText.test(name) ||
    name === "." ||
    name === ".."
  )
    throw new PresetError("presetNameInvalid");
  return name;
}

function checkKeys(raw: string) {
  const scopes: Set<string>[] = [];
  const tokens = raw.matchAll(/"(?:\\.|[^"\\])*"|[{}[\]]/g);
  for (const token of tokens) {
    const value = token[0];
    if (value === "{" || value === "[") {
      if (scopes.length >= 3) throw new PresetError("presetInvalid");
      scopes.push(new Set());
    } else if (value === "}" || value === "]") scopes.pop();
    else {
      let i = token.index + value.length;
      while (i < raw.length && /\s/.test(raw[i])) i++;
      const key: string = JSON.parse(value);
      if (unsafeText.test(key)) throw new PresetError("presetUnsafe");
      if (raw[i] !== ":") continue;
      if (!/^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}$/.test(key) || reserved.test(key))
        throw new PresetError("presetUnsafe");
      const scope = scopes[scopes.length - 1];
      if (!scope || scope.has(key) || scope.size >= 256) throw new PresetError("presetInvalid");
      if (key === "__proto__" || key === "prototype" || key === "constructor")
        throw new PresetError("presetUnsafe");
      scope.add(key);
    }
  }
}

export function presetDocument(raw: string) {
  if (raw.length > maxPresetBytes || new TextEncoder().encode(raw).length > maxPresetBytes)
    throw new PresetError("presetSize");
  let value: PresetValue;
  try {
    value = JSON.parse(raw);
  } catch {
    throw new PresetError("presetInvalid");
  }
  if (!presetRecord(value)) throw new PresetError("presetInvalid");
  checkKeys(raw);
  return value;
}

export async function presetFile(file: File) {
  if (file.size > maxPresetBytes) throw new PresetError("presetSize");
  if (!file.name.toLowerCase().endsWith(".json") || !file.size)
    throw new PresetError("presetInvalid");
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
  } catch {
    throw new PresetError("presetInvalid");
  }
}

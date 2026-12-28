import { saveBlob } from "@/lib/api/request";
import type { JsonValue } from "@/types/json";

const MAX_BYTES = 1_000_000;

export class UnreadableJsonFile extends Error {
  constructor() {
    super("unreadable_json_file");
    this.name = "UnreadableJsonFile";
  }
}

export function saveJsonFile(document: JsonValue, name: string): void {
  const text = `${JSON.stringify(document, null, 2)}\n`;
  saveBlob(new Blob([text], { type: "application/json" }), `${name}.json`);
}

function parseJson(text: string): JsonValue {
  try {
    return JSON.parse(text);
  } catch {
    throw new UnreadableJsonFile();
  }
}

/** The document as plain JSON: only the server says what it describes. */
export async function readJsonFile(source: File | string): Promise<JsonValue> {
  if (!(source instanceof File)) return parseJson(source);
  if (source.size > MAX_BYTES) throw new UnreadableJsonFile();
  return parseJson(await source.text());
}

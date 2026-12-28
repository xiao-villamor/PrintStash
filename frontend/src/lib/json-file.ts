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

/** The file's content as plain JSON: only the server says what it describes. */
export async function readJsonFile(file: File): Promise<JsonValue> {
  if (file.size > MAX_BYTES) throw new UnreadableJsonFile();
  const text = await file.text();
  try {
    return JSON.parse(text);
  } catch {
    throw new UnreadableJsonFile();
  }
}

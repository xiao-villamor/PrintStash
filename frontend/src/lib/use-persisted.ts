import { useEffect } from "react";

/**
 * Keeps `text` in the browser under `key` for the next visit: null forgets it, and
 * undefined leaves what is there. A browser that refuses storage loses only that.
 */
export function usePersisted(
  area: "local" | "session",
  key: string,
  text: string | null | undefined,
): void {
  useEffect(() => {
    if (text === undefined) return;
    try {
      const storage = area === "local" ? localStorage : sessionStorage;
      if (text === null) storage.removeItem(key);
      else storage.setItem(key, text);
    } catch {
      return;
    }
  }, [area, key, text]);
}

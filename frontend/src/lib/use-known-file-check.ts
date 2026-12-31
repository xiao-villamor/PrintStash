import { useEffect, useRef, useState } from "react";

import { knownFiles, pairedMatches, type KnownFiles } from "@/lib/known-files";
import { getSessionVersion } from "@/lib/session-transport";

export type KnownFileCheck = "nothing-known" | "review" | "abandoned";

async function matchesOf(
  files: readonly File[],
  pair: { meshFile: File; gcodeFile: File } | null,
  signal: AbortSignal,
): Promise<KnownFiles> {
  try {
    const matches = await knownFiles(files, signal);
    return pair ? pairedMatches(matches, pair.meshFile, pair.gcodeFile) : matches;
  } catch {
    return new Map();
  }
}

/**
 * Look for the chosen files in the Library before they are sent, one check at a time.
 *
 * A check that fails counts as nothing known: the server never changes a Model that
 * the uploader did not confirm.
 */
export function useKnownFileCheck(open: boolean) {
  const running = useRef<AbortController | null>(null);
  const [matches, setMatches] = useState<KnownFiles | null>(null);
  useEffect(() => () => running.current?.abort(), []);
  useEffect(() => {
    if (!open) running.current?.abort();
  }, [open]);

  async function check(
    files: readonly File[],
    pair: { meshFile: File; gcodeFile: File } | null,
  ): Promise<KnownFileCheck> {
    if (running.current) return "abandoned";
    const session = getSessionVersion();
    const controller = new AbortController();
    running.current = controller;
    const found = await matchesOf(files, pair, controller.signal);
    if (controller.signal.aborted || session !== getSessionVersion()) return "abandoned";
    running.current = null;
    if (found.size === 0) return "nothing-known";
    setMatches(found);
    return "review";
  }

  function forget() {
    running.current?.abort();
    running.current = null;
    setMatches(null);
  }

  return { matches, check, forget };
}

/**
 * An identifier for one write, so the server can recognize a repeat.
 *
 * Installations served over plain HTTP on a local network have no
 * `crypto.randomUUID`. The server reads these 32 hexadecimal digits as a UUID.
 */
export function requestKey(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

export interface RequestKeys {
  keyFor: (intent: string) => string;
  settle: () => void;
}

/**
 * One key per intent. The same intent keeps its key until it settles, so a repeat
 * after a lost reply is safe. Settle it once the write is known to have ended: the
 * same intent is a new request from then on.
 */
export function createRequestKeys(): RequestKeys {
  let pending: { intent: string; key: string } | null = null;
  return {
    keyFor(intent) {
      if (pending?.intent !== intent) pending = { intent, key: requestKey() };
      return pending.key;
    },
    settle() {
      pending = null;
    },
  };
}

interface ReaderPort {
  open(options: { baudRate: number }): Promise<void>;
  readable: ReadableStream<Uint8Array> | null;
  close(): Promise<void>;
}

export function serialReader() {
  // SAFETY: Web Serial is optional in browsers and absent from the DOM declarations.
  return (navigator as Navigator & { serial?: { requestPort(): Promise<ReaderPort> } }).serial;
}

type Scan = { kind: "label"; ref: string } | { kind: "tag"; uid: string };

export async function scanRoll(port: ReaderPort, signal: AbortSignal): Promise<Scan> {
  signal.throwIfAborted();
  await port.open({ baudRate: 115200 });
  try {
    signal.throwIfAborted();
    if (!port.readable) throw new Error("reader_unavailable");
    const reader = port.readable.getReader();
    const cancel = () => void reader.cancel().catch(() => undefined);
    signal.addEventListener("abort", cancel, { once: true });
    try {
      let line = "";
      while (true) {
        const { done, value } = await reader.read();
        signal.throwIfAborted();
        if (done) throw new Error("reader_disconnected");
        for (const byte of value) {
          if (byte !== 10) {
            if (line.length < 40) line += String.fromCharCode(byte);
            continue;
          }
          const match = /^PS1 ([a-f0-9]{32})\r?$/.exec(line);
          if (match) return { kind: "label", ref: match[1] };
          const tag = /^PS2 ([a-f0-9]{14})\r?$/.exec(line);
          if (tag) return { kind: "tag", uid: tag[1] };
          if (line.startsWith("PS2 ")) throw new Error("invalid_scan");
          if (line.startsWith("PS1 ")) throw new Error("invalid_scan");
          line = "";
        }
      }
    } finally {
      signal.removeEventListener("abort", cancel);
      reader.releaseLock();
    }
  } finally {
    await port.close();
  }
}

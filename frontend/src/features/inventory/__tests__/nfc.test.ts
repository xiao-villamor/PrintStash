/** A USB reader may split a scan across packets or disappear while a roll is being read. */
import { describe, expect, it, vi } from "vitest";
import { scanRoll } from "../nfc";

function device(...chunks: string[]) {
  return {
    open: vi.fn<(options: { baudRate: number }) => Promise<void>>(async () => {}),
    close: vi.fn<() => Promise<void>>(async () => {}),
    readable: new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(new TextEncoder().encode(chunk));
      },
    }),
  };
}

describe("scanRoll", () => {
  const id = "0123456789abcdef0123456789abcdef";

  it("returns the first complete spool reference after boot output", async () => {
    const port = device("x".repeat(2000) + "\nPS", "1 " + id, "\r", "\nPS1 INVALID\n");
    await expect(scanRoll(port, new AbortController().signal)).resolves.toEqual({
      kind: "label",
      ref: id,
    });
    expect(port.open).toHaveBeenCalledWith({ baudRate: 115200 });
    expect(port.readable.locked).toBe(false);
    expect(port.close).toHaveBeenCalledOnce();
  });

  it.each(["INVALID", "NO_READER", "https://external.test", id + "a", id.toUpperCase()])(
    "closes the reader on invalid frame %s",
    async (input) => {
      const port = device("PS1 " + input + "\n");
      await expect(scanRoll(port, new AbortController().signal)).rejects.toThrow("invalid_scan");
      expect(port.close).toHaveBeenCalledOnce();
    },
  );

  it("reads a split UID without treating it as a label", async () => {
    const port = device("PS2 0400", "01aa0bff55\r\n");
    await expect(scanRoll(port, new AbortController().signal)).resolves.toEqual({
      kind: "tag",
      uid: "040001aa0bff55",
    });
  });

  it.each(["123", "04aabbcc112233x", "04aabbcc11223g", id])(
    "rejects malformed tag %s",
    async (uid) => {
      await expect(
        scanRoll(device("PS2 " + uid + "\n"), new AbortController().signal),
      ).rejects.toThrow("invalid_scan");
    },
  );

  it("releases the device on cancellation", async () => {
    const port = device();
    const controller = new AbortController();
    const pending = scanRoll(port, controller.signal);
    await vi.waitFor(() => expect(port.readable.locked).toBe(true));
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(port.readable.locked).toBe(false);
    expect(port.close).toHaveBeenCalledOnce();
  });
});

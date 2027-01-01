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

  it("ignores boot output and returns only the first complete spool reference", async () => {
    const port = device("x".repeat(2000) + "\nPS", "1 " + id, "\r", "\nPS1 INVALID\n");
    await expect(scanRoll(port, new AbortController().signal)).resolves.toBe(id);
    expect(port.open).toHaveBeenCalledWith({ baudRate: 115200 });
    expect(port.readable.locked).toBe(false);
    expect(port.close).toHaveBeenCalledOnce();
  });

  it.each(["INVALID", "NO_READER", "https://external.test", id + "a", id.toUpperCase()])(
    "rejects %s and closes the reader",
    async (input) => {
      const port = device("PS1 " + input + "\n");
      await expect(scanRoll(port, new AbortController().signal)).rejects.toThrow("invalid_scan");
      expect(port.close).toHaveBeenCalledOnce();
    },
  );

  it("cancels a pending read and releases the device", async () => {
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

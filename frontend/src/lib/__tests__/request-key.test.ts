/**
 * A lost reply leaves the user unsure whether a write happened. Repeating it with
 * the same key is safe; repeating it with a new one prints the plate twice.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { createRequestKeys, requestKey } from "@/lib/request-key";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("requestKey", () => {
  it("needs no secure context", () => {
    vi.stubGlobal("crypto", {
      getRandomValues: (bytes: Uint8Array) => bytes.fill(10),
    });

    expect(requestKey()).toBe("0a".repeat(16));
  });

  it("differs between requests", () => {
    expect(requestKey()).not.toBe(requestKey());
  });
});

describe("createRequestKeys", () => {
  it("keeps the key while the same intent is unsettled", () => {
    const keys = createRequestKeys();

    expect(keys.keyFor("one copy")).toBe(keys.keyFor("one copy"));
  });

  it("changes the key with the intent", () => {
    const keys = createRequestKeys();

    expect(keys.keyFor("one copy")).not.toBe(keys.keyFor("two copies"));
  });

  it("treats the same intent as new once settled", () => {
    const keys = createRequestKeys();
    const first = keys.keyFor("one copy");

    keys.settle();

    expect(keys.keyFor("one copy")).not.toBe(first);
  });
});

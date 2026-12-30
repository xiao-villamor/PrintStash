/** A label is printed once and lives for years, so its address must be the one a phone can open. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { bedLabelAddress } from "../address";

const openedAt = (origin: string) => vi.stubGlobal("window", { location: { origin } });

describe("bedLabelAddress", () => {
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    "http://192.168.1.20:3000",
    "http://printstash.local",
    "https://prints.example.com",
    "http://[fd00::20]:3000",
    "http://127.example.com",
  ])("uses the address this browser has open at %s", (origin) => {
    openedAt(origin);

    expect(bedLabelAddress(8)).toEqual({
      url: `${origin}/printers/8/bed`,
      onlyThisComputer: false,
    });
  });

  it.each([
    "http://localhost:3000",
    "http://printstash.localhost",
    "http://127.0.0.1:3000",
    "http://127.0.1.1",
    "http://[::1]:3000",
    "http://0.0.0.0:3000",
  ])("knows that no phone can open %s", (origin) => {
    openedAt(origin);

    expect(bedLabelAddress(8).onlyThisComputer).toBe(true);
  });

  it("carries nothing besides the printer", () => {
    openedAt("https://prints.example.com");

    const { search, hash, username, password } = new URL(bedLabelAddress(8).url);
    expect([search, hash, username, password].join("")).toBe("");
  });
});

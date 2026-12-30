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

    expect(bedLabelAddress("/bed/k3y")).toEqual({
      url: `${origin}/bed/k3y`,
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

    expect(bedLabelAddress("/bed/k3y").onlyThisComputer).toBe(true);
  });

  it("carries nothing besides the label", () => {
    openedAt("https://prints.example.com");

    const { search, hash, username, password } = new URL(bedLabelAddress("/bed/k3y").url);
    expect([search, hash, username, password].join("")).toBe("");
  });
});

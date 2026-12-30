/** Startup intent and remembered collection identity stay scoped to the current account. */
import { beforeEach, describe, expect, it } from "vitest";
import {
  cleanLibraryEntry,
  readLastCollectionId,
  rememberCollectionId,
  setStartupPage,
} from "../entry";
import {
  clearOidcReturn,
  landingAfterSignIn,
  readOidcReturn,
  signInReturn,
  stageOidcReturn,
} from "@/features/auth/return-destination";

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

describe("Workshop startup", () => {
  it("defaults to Home without a browser preference", () => {
    expect(landingAfterSignIn(1, null)).toBe("/home");
  });

  it("isolates a startup preference to its user", () => {
    expect(setStartupPage(1, "/")).toBe(true);
    expect(landingAfterSignIn(1, null)).toBe("/");
    expect(landingAfterSignIn(2, null)).toBe("/home");
  });

  it.each([
    ["/", "navigate", true],
    ["/", "reload", false],
    ["/", "back_forward", false],
    ["/?c=Models", "navigate", false],
    ["/#target", "navigate", false],
    ["/home", "navigate", false],
  ] as const)("classifies document entry %s (%s)", (href, type, clean) => {
    expect(cleanLibraryEntry(href, type)).toBe(clean);
  });

  it("restores an authorized route shape with repeated filters", () => {
    setStartupPage(1, "/home");
    expect(landingAfterSignIn(1, "/?tag=a&tag=b&c=Test")).toBe("/?tag=a&tag=b&c=Test");
  });

  it("preserves Library return state on a valid model deep link", () => {
    const href = "/models/5?return=%2F%3Ftype%3Dall%26sort%3Ddate-desc";
    expect(signInReturn(href)).toBe(href);
  });

  it("returns to the bed whose label was scanned", () => {
    expect(landingAfterSignIn(1, "/bed/s5nqZWGg1Fo-jwoeN50hoQ")).toBe(
      "/bed/s5nqZWGg1Fo-jwoeN50hoQ",
    );
  });

  it("strips an unsafe nested return while preserving the model destination", () => {
    expect(signInReturn("/models/5?return=https%3A%2F%2Fexample.test")).toBe("/models/5");
  });

  it.each([
    "https://example.test/home",
    "//example.test/home",
    "/\\example.test/home",
    "/%2f%2fexample.test",
    "/login",
    "/setup-appearance",
    "/getting-started",
    "/mcp/consent/example",
    "/api/v1/auth/logout",
    "/printers/2/stop",
    "/bed/short",
    "/bed/s5nqZWGg1Fo-jwoeN50hoQ/clear",
    "/models/1/../../home",
    "/?upload=1",
    "/?newCollection=1",
    "/?return=https://example.test",
    "/?tag=a&%75pload=1",
  ])("rejects an unsafe sign-in return %s", (href) => {
    expect(signInReturn(href)).toBeNull();
  });

  it("consumes a fresh OIDC return once", () => {
    stageOidcReturn("/models/12", 100);
    expect(readOidcReturn(true, 101)).toBe("/models/12");
    clearOidcReturn();
    expect(readOidcReturn(true, 102)).toBeNull();
  });

  it("clears OIDC intent on unrelated entry", () => {
    stageOidcReturn("/models/12", 100);
    expect(readOidcReturn(false, 101)).toBeNull();
    clearOidcReturn();
    expect(readOidcReturn(true, 102)).toBeNull();
  });

  it("drops expired OIDC intent", () => {
    stageOidcReturn("/models/12", 100);
    expect(readOidcReturn(true, 900_000)).toBeNull();
  });

  it("only recalls an identity saved by the same collection visitor", () => {
    localStorage.setItem("printstash.last.collection", "Other person's collection");
    rememberCollectionId(1, 23);
    expect(readLastCollectionId(1)).toBe(23);
    expect(readLastCollectionId(2)).toBeNull();
  });
});

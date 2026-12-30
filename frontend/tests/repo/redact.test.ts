/** Evidence leaves the machine in reports, so no credential may survive in it. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { redact } from "../e2e-real/observer/redact";

const JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl";

describe("redact", () => {
  it.each([
    { text: `Authorization: Bearer ${JWT}`, secret: JWT },
    { text: `sent Bearer abc.def-1`, secret: "abc.def-1" },
    { text: `sent Basic dXNlcjpwYXNz`, secret: "dXNlcjpwYXNz" },
    { text: `Cookie: printstash_session=${JWT}; theme=dark`, secret: JWT },
    { text: `printstash_session=opaque-value`, secret: "opaque-value" },
    { text: `{"password":"hunter2","user":"a"}`, secret: "hunter2" },
    { text: `{"access_token": "abcdef"}`, secret: "abcdef" },
    { text: `api_key=k-123`, secret: "k-123" },
    { text: `token ${JWT} was refused`, secret: JWT },
    { text: "ws://127.0.0.1/api/v1/events/ws?ticket=one-use", secret: "one-use" },
    { text: "/api/v1/files/3?signature=abc&expires=1", secret: "abc" },
    { text: "/share/Zk39aLq0PwX7vbN2mR5t/files", secret: "Zk39aLq0PwX7vbN2mR5t" },
    { text: "/bed/s5nqZWGg1Fo-jwoeN50hoQ", secret: "s5nqZWGg1Fo-jwoeN50hoQ" },
    { text: "http://user:pass@printer.local/", secret: "user:pass" },
  ])("hides the secret of $text", ({ text, secret }) => {
    expect(redact(text)).not.toContain(secret);
  });
  it.each(["admin 1234", "admin%201234"])("hides a known secret written as %s", (written) => {
    expect(redact(`refused ${written} here`, ["admin 1234"])).toBe("refused [hidden] here");
  });
  it("keeps what identifies a problem", () => {
    const text = "GET /api/v1/models/12/print-jobs answered 500: disk is full";
    expect(redact(text)).toBe(text);
  });
});

/** Provision a disposable real PrintStash installation through its public API. */
import { randomBytes } from "node:crypto";

export async function readJson<T>(response: Response, action: string): Promise<T> {
  if (!response.ok) {
    throw new Error(`${action} failed with HTTP ${response.status}: ${await response.text()}`);
  }
  return response.json();
}

export async function prepareCaptureServer(vault: string) {
  const preparation = await fetch(`${vault}/api/v1/setup/session`, {
    method: "POST",
    headers: { Origin: vault },
  });
  const cookie = preparation.headers.get("set-cookie")?.split(";")[0] ?? "";
  const { csrf } = await readJson<{ csrf: string }>(preparation, "browser preparation");
  const suffix = randomBytes(8).toString("hex");
  const { access_token: accessToken } = await readJson<{ access_token: string }>(
    await fetch(`${vault}/api/v1/setup`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Origin: vault,
        Cookie: cookie,
        "X-PrintStash-Setup-CSRF": csrf,
      },
      body: JSON.stringify({
        username: `ci-owner-${suffix}`,
        password: `PrintStash-ci-${randomBytes(16).toString("hex")}`,
        storage_backend: "local",
      }),
    }),
    "first-run setup",
  );
  const headers = { Authorization: `Bearer ${accessToken}` };
  const pairing = await readJson<{ code: string; expires_at: string }>(
    await fetch(`${vault}/api/v1/browser-pairings`, { method: "POST", headers }),
    "pairing code creation",
  );
  return { accessToken, headers, pairing, suffix };
}

import { requestApi, sendAction, sendJson } from "./request";

export type OctoPrintKeyDecision = "waiting" | "allowed" | "refused" | "expired";

const path = "/api/v1/octoprint-key-requests";

/** Whether the OctoPrint at `address` can be asked for a key. */
export function readOctoPrintKeySupport(address: string) {
  return sendJson<{ supported: boolean }>(`${path}/support`, "POST", { address });
}

/** Ask OctoPrint for a key. The answer names the request; the key stays on the server. */
export function askOctoPrintForKey(address: string) {
  return sendJson<{ id: string }>(path, "POST", { address });
}

/** Resolves when somebody decides, or after a while with `waiting`. */
export function waitForOctoPrintKey(id: string, signal: AbortSignal) {
  return requestApi<{ state: OctoPrintKeyDecision }>(`${path}/${id}/wait`, {
    method: "POST",
    signal,
  });
}

export function forgetOctoPrintKeyRequest(id: string) {
  return sendAction(`${path}/${id}`, "DELETE");
}

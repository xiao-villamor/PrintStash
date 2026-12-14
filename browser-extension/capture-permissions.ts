import type { BrowserProviderAdapter } from "./browser-provider-adapter.ts";
import { CaptureFailure } from "./capture-failure.ts";

export const RECHECK_FILES = "Check for files again";
export const UPLOAD_FILE = "Upload selected file";

type Access = "publication" | "local_file_photos";
const messages = {
  denied: "Permission to download was not granted.",
  contains_timeout: "The browser did not confirm file access in time.",
  contains_failed: "The browser could not check file access.",
  request_failed: "The browser could not request file access.",
};

export function fileAccessFailure(
  problem: keyof typeof messages,
  access: Access,
  cause?: unknown,
): CaptureFailure {
  // A local file is already attached. Reopening the chooser here would clear
  // the photo selection, so leave the review intact for the user's retry.
  const local = access === "local_file_photos";
  const action = local
    ? `Select “${UPLOAD_FILE}” and allow photo access, or deselect photos under Images.`
    : `Select “${RECHECK_FILES}” to allow access, or attach a downloaded file.`;
  return new CaptureFailure(
    `capture_permission_${problem}`,
    `${messages[problem]} ${action}`,
    local ? "retry" : "attach_file",
    { cause, providerCode: problem === "contains_timeout" ? "timeout" : undefined },
  );
}

/** Bound the browser's grant lookup, never the user's time to read the prompt. */
export async function ensureOriginPermissions(
  permissions: BrowserProviderAdapter["permissions"],
  origins: string[],
  access: Access,
  checkTimeoutMs: number,
) {
  async function granted(sites: string[]): Promise<boolean> {
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      return await Promise.race([
        permissions.contains({ origins: sites }),
        new Promise<never>((_resolve, reject) => {
          timer = setTimeout(
            () => reject(fileAccessFailure("contains_timeout", access)),
            checkTimeoutMs,
          );
        }),
      ]);
    } catch (error) {
      if (error instanceof CaptureFailure) throw error;
      throw fileAccessFailure("contains_failed", access, error);
    } finally {
      if (timer !== undefined) clearTimeout(timer);
    }
  }

  if (await granted(origins)) return;
  const missing = (
    await Promise.all(origins.map(async (origin) => ((await granted([origin])) ? null : origin)))
  ).filter((origin) => origin !== null);
  if (!missing.length) return;
  let allowed: boolean;
  try {
    allowed = await permissions.request({ origins: missing });
  } catch (error) {
    throw fileAccessFailure("request_failed", access, error);
  }
  if (!allowed) throw fileAccessFailure("denied", access);
}

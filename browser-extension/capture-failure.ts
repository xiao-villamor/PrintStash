/**
 * The one failure type a capture step raises.
 *
 * A provider adapter or transport translates what went wrong once, where it
 * understands the cause, into a bounded diagnostic code, user-facing copy and
 * the recovery the user can take. The popup chooses its next screen from
 * `recovery` alone; it never inspects the wording.
 */
import type { SourceProviderLabel } from "./source-providers.ts";

/**
 * What the user can do next.
 *
 * - `attach_file`: automatic download is unavailable; choose a downloaded file.
 * - `sign_in`: sign in on the provider's page in this tab, then import again.
 * - `reconnect`: the PrintStash connection is no longer valid.
 * - `retry`: a transient failure; importing again may succeed.
 */
export type CaptureRecovery = "attach_file" | "sign_in" | "reconnect" | "retry";

/** Failure categories a provider reports for its own page, API or files. */
export type ProviderFailureCode =
  | "auth_required"
  | "challenge"
  | "contract_changed"
  | "cors_failure"
  | "request_failed"
  | "response_too_large"
  | "response_too_deep"
  | "too_many_files"
  | "timeout"
  | "files_missing"
  | "invalid_file_data"
  | "unsupported_host";

export class CaptureFailure extends Error {
  readonly diagnosticCode: string;
  readonly recovery: CaptureRecovery;
  readonly provider?: SourceProviderLabel;
  readonly providerCode?: ProviderFailureCode;
  /** Structured data the page exposed before failing, reused for a manual draft. */
  readonly jsonLd?: readonly string[];

  constructor(
    diagnosticCode: string,
    message: string,
    recovery: CaptureRecovery,
    detail: {
      provider?: SourceProviderLabel;
      providerCode?: ProviderFailureCode;
      jsonLd?: readonly string[];
      cause?: unknown;
    } = {},
  ) {
    super(message, detail.cause === undefined ? undefined : { cause: detail.cause });
    this.name = "CaptureFailure";
    this.diagnosticCode = diagnosticCode;
    this.recovery = recovery;
    if (detail.provider) this.provider = detail.provider;
    if (detail.providerCode) this.providerCode = detail.providerCode;
    if (detail.jsonLd) this.jsonLd = detail.jsonLd;
  }
}

/** A provider failure whose remedy is the provider's own page or a manual file. */
export function providerFailure(
  provider: SourceProviderLabel,
  diagnosticCode: string,
  providerCode: ProviderFailureCode,
  message: string,
  detail: { jsonLd?: readonly string[]; cause?: unknown } = {},
): CaptureFailure {
  return new CaptureFailure(
    diagnosticCode,
    message,
    providerCode === "auth_required" ? "sign_in" : "attach_file",
    { provider, providerCode, ...detail },
  );
}

export function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

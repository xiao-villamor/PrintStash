import { Loader2 } from "lucide-react";

import { PageFailure } from "@/components/page-failure";
import { parseApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";

export function SharedLinkLoading() {
  return (
    <div
      role="status"
      aria-label={uiText("Loading…")}
      className="flex min-h-screen items-center justify-center bg-background"
    >
      <Loader2 className="size-5 animate-spin text-muted-foreground" aria-hidden />
    </div>
  );
}

/** A link that is wrong, expired or revoked reads the same, so nobody learns which exist. */
export function SharedLinkFailure({
  error,
  retrying,
  onRetry,
  title,
  refusal,
}: {
  error: Error;
  retrying: boolean;
  onRetry: () => void;
  title?: string;
  refusal?: string;
}) {
  const { status, code } = parseApiError(error);
  const refused = [401, 403, 404, 410, 422].includes(status);
  return (
    <div className="grid min-h-screen">
      <PageFailure
        kind={refused ? "not-found" : code === "network_unreachable" ? "offline" : "unavailable"}
        title={title ?? uiText("Share unavailable")}
        description={
          refused
            ? (refusal ?? uiText("This share link is invalid, expired, or revoked."))
            : uiText("share.loadError")
        }
        onRetry={refused ? undefined : onRetry}
        retrying={retrying}
      />
    </div>
  );
}

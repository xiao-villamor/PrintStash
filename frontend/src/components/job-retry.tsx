import { useState } from "react";

import { Button } from "@/components/ui/button";
import { retryJob } from "@/lib/api/jobs";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import type { JobStatus } from "@/types";

export function JobRetry({
  jobId,
  onRetried,
}: {
  jobId: string;
  onRetried: (job: JobStatus) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function retry() {
    setBusy(true);
    setError(null);
    try {
      onRetried(await retryJob(jobId));
    } catch (cause) {
      setError(userMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-2 space-y-2 text-xs">
      <Button size="xs" variant="outline" loading={busy} onClick={() => void retry()}>
        {uiText("Retry")}
      </Button>
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}

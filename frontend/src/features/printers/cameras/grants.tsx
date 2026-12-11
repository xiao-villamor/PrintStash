import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { RadioOption } from "@/components/ui/radio-option";
import { Skeleton } from "@/components/ui/skeleton";
import { listCameraGrants, setCameraGrant, type CameraRole } from "@/lib/api/printer-cameras";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { cameraKeys } from "./queries";

type GrantChoice = CameraRole | "none";

function grantName(choice: GrantChoice) {
  switch (choice) {
    case "none":
      return uiText("No camera access");
    case "view":
      return uiText("View cameras");
    case "manage":
      return uiText("Manage cameras");
  }
}

const CHOICES: GrantChoice[] = ["none", "view", "manage"];

/** Camera access is its own grant, saved explicitly like the printer role beside it. */
export function CameraGrantField({ printer, user }: { printer: number; user: number }) {
  const client = useQueryClient();
  const [draft, setDraft] = useState<GrantChoice>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string>();
  const grants = useQuery({
    queryKey: cameraKeys.grants(printer),
    queryFn: ({ signal }) => listCameraGrants(printer, signal),
  });
  const saved: GrantChoice = grants.data?.find((grant) => grant.user_id === user)?.role ?? "none";
  const choice = draft ?? saved;

  async function save() {
    setSaving(true);
    setError(undefined);
    try {
      await setCameraGrant(printer, user, choice === "none" ? null : choice);
      await client.invalidateQueries({ queryKey: cameraKeys.grants(printer) });
      setDraft(undefined);
    } catch (failure) {
      setError(userMessage(failure));
    } finally {
      setSaving(false);
    }
  }

  return (
    <fieldset className="space-y-2 border-t border-border pt-3" disabled={saving}>
      <legend className="text-field font-medium">{uiText("Camera access")}</legend>
      <p className="text-xs text-muted-foreground">
        {uiText("Camera access is separate from printer access.")}
      </p>
      {grants.isPending ? (
        <div className="grid gap-1 sm:grid-cols-3" role="status" aria-label={uiText("Loading…")}>
          <Skeleton className="h-9" />
          <Skeleton className="h-9" />
          <Skeleton className="h-9" />
        </div>
      ) : grants.isError ? (
        <ErrorState
          message={userMessage(grants.error)}
          onRetry={() => void grants.refetch()}
          retrying={grants.isFetching}
        />
      ) : (
        <div className="flex flex-wrap items-center gap-3">
          <div className="grid flex-1 gap-1 sm:grid-cols-3">
            {CHOICES.map((option) => (
              <RadioOption
                key={option}
                name={`camera-grant-${printer}-${user}`}
                checked={choice === option}
                onChange={() => setDraft(option)}
              >
                {grantName(option)}
              </RadioOption>
            ))}
          </div>
          <Button
            variant="outline"
            size="sm"
            disabled={choice === saved}
            loading={saving}
            onClick={() => void save()}
          >
            {uiText("Save camera access")}
          </Button>
        </div>
      )}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </fieldset>
  );
}

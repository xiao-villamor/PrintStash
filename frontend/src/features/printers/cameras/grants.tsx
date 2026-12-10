import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { inputClasses } from "@/components/ui/input";
import { listCameraGrants, setCameraGrant, type CameraRole } from "@/lib/api/printer-cameras";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { cameraKeys } from "./queries";

export function CameraGrantField({ printer, user }: { printer: number; user: number }) {
  const client = useQueryClient();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string>();
  const grants = useQuery({
    queryKey: cameraKeys.grants(printer),
    queryFn: ({ signal }) => listCameraGrants(printer, signal),
  });
  const role = grants.data?.find((grant) => grant.user_id === user)?.role ?? "";

  async function change(next: CameraRole | null) {
    setSaving(true);
    setError(undefined);
    try {
      await setCameraGrant(printer, user, next);
      await client.invalidateQueries({ queryKey: cameraKeys.grants(printer) });
    } catch (failure) {
      setError(userMessage(failure));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-2 border-t border-border pt-3">
      <label className="settings-preference-row">
        <span className="text-field font-medium">{uiText("Camera access")}</span>
        <select
          className={inputClasses}
          value={role}
          disabled={!grants.isSuccess || saving}
          onChange={(event) => {
            const value = event.target.value;
            if (value === "view" || value === "manage" || value === "") void change(value || null);
          }}
        >
          <option value="">{uiText("No camera access")}</option>
          <option value="view">{uiText("View cameras")}</option>
          <option value="manage">{uiText("Manage cameras")}</option>
        </select>
      </label>
      <p className="text-xs text-muted-foreground">
        {uiText("Camera access is separate from printer access.")}
      </p>
      {(error || grants.isError) && (
        <p role="alert" className="text-sm text-destructive">
          {error ?? userMessage(grants.error)}
        </p>
      )}
    </div>
  );
}

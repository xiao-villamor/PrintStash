import { useState } from "react";
import { McpConnectionCard } from "@/components/mcp-connection-card";
import { ApiKeysCard } from "@/components/settings/api-keys-card";
import { NEW_KEY, type KeyDraft } from "@/components/settings/api-key-access";
import { CreateKeyDialog } from "@/components/settings/create-key-dialog";
import { KeyReadyDialog } from "@/components/settings/key-ready-dialog";
import { SlicerCard } from "@/components/settings/slicer-card";
import type { ApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { EngineSettingsCard } from "@/features/slicing/engine-settings";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import "./access-settings.css";

/** What acts for this account: its keys, and the assistants it connects. */
export function ApiSettings({
  active,
  userId,
  admin,
  apiKeys,
}: {
  active: boolean;
  userId: number;
  admin: boolean;
  apiKeys: ApiKeyIssuing;
}) {
  useUiLocale();
  const [draft, setDraft] = useState(NEW_KEY);
  const [creating, setCreating] = useState(false);
  const [slicerKey, setSlicerKey] = useState<KeyDraft | null>(null);
  const [revoking, setRevoking] = useState<number | null>(null);
  const revokingKey = apiKeys.keys.find((key) => key.id === revoking);
  return (
    <>
      <ConfirmModal
        open={revoking !== null}
        onClose={() => setRevoking(null)}
        onConfirm={() => {
          setRevoking(null);
          if (revoking !== null) void apiKeys.revoke(revoking);
        }}
        title={uiText("Revoke this API key?")}
        description={uiText(
          "Anything using {name} stops working immediately. This cannot be undone.",
          { name: revokingKey?.name ?? "" },
        )}
        confirmLabel={uiText("Revoke API key")}
      />
      {active && (
        <div className="settings-grouped">
          {creating && (
            <CreateKeyDialog
              apiKeys={apiKeys}
              draft={draft}
              onEdit={setDraft}
              onClose={() => setCreating(false)}
            />
          )}
          {slicerKey && (
            <CreateKeyDialog
              apiKeys={apiKeys}
              draft={slicerKey}
              onEdit={setSlicerKey}
              onClose={() => setSlicerKey(null)}
            />
          )}
          <KeyReadyDialog apiKeys={apiKeys} />
          <ApiKeysCard
            apiKeys={apiKeys}
            onCreate={() => setCreating(true)}
            onRevoke={setRevoking}
          />
          <SlicerCard apiKeys={apiKeys} onCreateKey={setSlicerKey} />
          <EngineSettingsCard userId={userId} admin={admin} />
          <McpConnectionCard userId={userId} admin={admin} />
        </div>
      )}
    </>
  );
}

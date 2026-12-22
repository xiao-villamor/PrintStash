import { useState } from "react";
import { McpConnectionCard } from "@/components/mcp-connection-card";
import { ApiKeysCard, type KeyDraft } from "@/components/settings/api-keys-card";
import { CollectionAccessCard } from "@/components/settings/collection-access-card";
import { PrinterAccessCard } from "@/components/settings/printer-access-card";
import type { ApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { useCollectionAccess } from "@/components/settings/use-collection-access";
import { usePrinterGrants } from "@/components/settings/use-printer-grants";
import { useUserAdministration } from "@/components/settings/use-user-administration";
import { UsersCard } from "@/components/settings/users-card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { useAuth } from "@/lib/auth-context";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import "./access-settings.css";

const NEW_KEY: KeyDraft = { name: "Programmatic access", access: "account", expiry: "" };

/**
 * Accounts, what each may open or use, and the keys that act for them.
 *
 * It stays mounted while another section is open, so unfinished accounts, grants
 * and keys, and the changes still being written, outlast the visit.
 */
export function AccessSettings({ active, apiKeys }: { active: boolean; apiKeys: ApiKeyIssuing }) {
  useUiLocale();
  const { user } = useAuth();
  const accounts = useUserAdministration(active);
  const collections = useCollectionAccess(active, accounts);
  const printers = usePrinterGrants(active, accounts);
  const [keyDraft, setKeyDraft] = useState(NEW_KEY);
  const [revokeKeyId, setRevokeKeyId] = useState<number | null>(null);
  return (
    <>
      <ConfirmModal
        open={revokeKeyId !== null}
        onClose={() => setRevokeKeyId(null)}
        onConfirm={() => {
          const id = revokeKeyId;
          setRevokeKeyId(null);
          if (id !== null) void apiKeys.revoke(id);
        }}
        title={uiText("Revoke this API key?")}
        description={uiText(
          "Anything using this key stops working immediately. This cannot be undone.",
        )}
        confirmLabel={uiText("Revoke API key")}
      />
      {active && (
        <div className="settings-grouped">
          {user?.is_superuser && <UsersCard accounts={accounts} />}
          {user?.is_superuser && <CollectionAccessCard access={collections} accounts={accounts} />}
          {user?.is_superuser && <PrinterAccessCard grants={printers} accounts={accounts} />}
          <ApiKeysCard
            apiKeys={apiKeys}
            draft={keyDraft}
            onEdit={setKeyDraft}
            onRevoke={setRevokeKeyId}
          />
          {user && <McpConnectionCard key={user.id} userId={user.id} />}
        </div>
      )}
    </>
  );
}

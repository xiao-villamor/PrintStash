import {
  API_KEY_ACCESS,
  NEW_KEY,
  keyExpiry,
  type KeyDraft,
  apiKeyAccessDetail,
  apiKeyAccessLabel,
} from "@/components/settings/api-key-access";
import { formatDate } from "@/components/settings/settings-format";
import type { ApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { SettingsSegmented } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { FieldErrors } from "@/components/ui/field-errors";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { useFormValidation } from "@/lib/form-validation";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

export function CreateKeyDialog({
  apiKeys,
  draft,
  onEdit,
  onClose,
}: {
  apiKeys: ApiKeyIssuing;
  draft: KeyDraft;
  onEdit: (draft: KeyDraft) => void;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const validation = useFormValidation();
  const { busy, query } = apiKeys;
  const expires = keyExpiry(draft.lifetime);

  async function create() {
    const issued = await apiKeys.issue({
      extension: false,
      name: draft.name,
      options: { access: draft.access, ...(expires && { expires_at: expires }) },
    });
    if (!issued) return;
    onEdit(NEW_KEY);
    onClose();
  }

  return (
    <Modal
      open
      onClose={() => {
        if (!busy) onClose();
      }}
      title={uiText("Create API key")}
      className="settings-dialog sm:max-w-130"
      footer={
        <>
          <Button variant="outline" onClick={onClose} disabled={busy}>
            {t("Cancel")}
          </Button>
          <Button
            type="submit"
            form="create-key-form"
            loading={busy}
            disabled={query.isError || query.isPending}
          >
            {uiText("Create key")}
          </Button>
        </>
      }
    >
      <form
        id="create-key-form"
        className="grid gap-5"
        {...validation.formProps}
        onSubmit={(event) =>
          validation.handle(event, () => {
            event.preventDefault();
            void create();
          })
        }
      >
        <FieldErrors errors={validation.errors}>
          <FormField
            htmlFor="api-key-name"
            label={uiText("Name")}
            hint={uiText("What will use it, so you recognise it later.")}
            hintId="api-key-name-hint"
          >
            <Input
              id="api-key-name"
              value={draft.name}
              onChange={(event) => onEdit({ ...draft, name: event.target.value })}
              maxLength={128}
              autoComplete="off"
              aria-describedby="api-key-name-hint"
              required
            />
          </FormField>
          <fieldset className="grid gap-1.5">
            <legend className="mb-1.5 text-field font-medium">{uiText("What it can do")}</legend>
            <div className="overflow-clip rounded-md border border-border">
              {API_KEY_ACCESS.map((access) => (
                <label
                  key={access}
                  className="flex cursor-action items-start gap-3 border-t border-border px-3 py-2.5 first:border-t-0 hover:bg-popover-hover has-checked:bg-accent"
                >
                  <input
                    type="radio"
                    name="api-key-access"
                    value={access}
                    checked={draft.access === access}
                    onChange={() => onEdit({ ...draft, access })}
                    className="mt-0.5 size-4 shrink-0 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                  />
                  <span className="min-w-0">
                    <span className="block text-sm font-medium">{apiKeyAccessLabel(access)}</span>
                    <span className="block text-field text-muted-foreground">
                      {apiKeyAccessDetail(access)}
                    </span>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <div className="grid gap-1.5">
            <p className="text-field font-medium">{uiText("Expires")}</p>
            <SettingsSegmented
              label={uiText("Expires")}
              value={draft.lifetime}
              fill
              options={[
                { value: "30", label: t("access.days", { count: 30 }) },
                { value: "90", label: t("access.days", { count: 90 }) },
                { value: "365", label: uiText("1 year") },
                { value: "never", label: uiText("Never") },
              ]}
              onChange={(lifetime) => onEdit({ ...draft, lifetime })}
            />
            <p className="text-xs text-muted-foreground">
              {expires
                ? t("access.stopsWorking", { date: formatDate(expires) })
                : uiText("Works until you revoke it.")}
            </p>
          </div>
        </FieldErrors>
      </form>
    </Modal>
  );
}

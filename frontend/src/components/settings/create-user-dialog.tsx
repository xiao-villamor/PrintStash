import type { UserAdministration } from "@/components/settings/use-user-administration";
import { Button } from "@/components/ui/button";
import { FieldErrors } from "@/components/ui/field-errors";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { PasswordToggle } from "@/components/ui/password-toggle";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

export function CreateUserDialog({ accounts }: { accounts: UserAdministration }) {
  const { t } = useI18n();
  const { query, busy, creation } = accounts;
  const { draft, setDraft, passwordsShown, setPasswordsShown, validation } = creation;
  const { username, email, password, confirmation } = draft;
  const passwordsMatch = password === confirmation;
  return (
    <Modal
      open={creation.open}
      onClose={creation.close}
      title={t("Create user")}
      description={uiText("Choose the credentials this person will use to sign in.")}
      className="settings-dialog sm:max-w-md"
      footer={
        <>
          <Button variant="outline" onClick={creation.close} disabled={busy === "create"}>
            {t("Cancel")}
          </Button>
          <Button
            type="submit"
            form="create-user-form"
            loading={busy === "create"}
            disabled={busy !== null || !query.isSuccess}
          >
            {uiText("Create")}
          </Button>
        </>
      }
    >
      <form
        id="create-user-form"
        className="grid gap-4"
        {...validation.formProps}
        onSubmit={(event) =>
          validation.handle(event, () => {
            event.preventDefault();
            void creation.submit();
          })
        }
      >
        <FieldErrors errors={validation.errors}>
          <FormField htmlFor="new-user-username" label={uiText("Username")}>
            <Input
              id="new-user-username"
              value={username}
              onChange={(event) =>
                setDraft((current) => ({
                  ...current,
                  username: event.target.value,
                }))
              }
              minLength={3}
              maxLength={128}
              autoComplete="off"
              required
            />
          </FormField>
          <FormField htmlFor="new-user-email" label={uiText("Email")} optional>
            <Input
              id="new-user-email"
              value={email}
              onChange={(event) =>
                setDraft((current) => ({
                  ...current,
                  email: event.target.value,
                }))
              }
              type="email"
              maxLength={255}
              autoComplete="off"
            />
          </FormField>
          <FormField
            htmlFor="new-user-password"
            label={uiText("Initial password")}
            hint={uiText("Initial password: at least 8 characters.")}
            hintId="new-user-password-help"
          >
            <div className="relative">
              <Input
                id="new-user-password"
                value={password}
                onChange={(event) =>
                  setDraft((current) => ({
                    ...current,
                    password: event.target.value,
                  }))
                }
                className="pe-10"
                type={passwordsShown ? "text" : "password"}
                minLength={8}
                maxLength={256}
                autoComplete="new-password"
                aria-describedby="new-user-password-help"
                required
              />
              <PasswordToggle
                visible={passwordsShown}
                onToggle={() => setPasswordsShown((visible) => !visible)}
                controls="new-user-password new-user-confirmation"
                label={uiText(passwordsShown ? "Hide passwords" : "Show passwords")}
              />
            </div>
          </FormField>
          <FormField
            htmlFor="new-user-confirmation"
            label={uiText("Confirm password")}
            errorId="new-user-password-mismatch"
            error={
              confirmation !== "" && !passwordsMatch ? uiText("Passwords do not match.") : undefined
            }
          >
            <Input
              id="new-user-confirmation"
              value={confirmation}
              onChange={(event) =>
                setDraft((current) => ({
                  ...current,
                  confirmation: event.target.value,
                }))
              }
              type={passwordsShown ? "text" : "password"}
              maxLength={256}
              autoComplete="new-password"
              aria-invalid={confirmation !== "" && !passwordsMatch}
              aria-describedby={
                confirmation !== "" && !passwordsMatch ? "new-user-password-mismatch" : undefined
              }
              required
            />
          </FormField>
        </FieldErrors>
      </form>
    </Modal>
  );
}

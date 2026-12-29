import { useId, type ReactNode } from "react";
import type { TelegramText } from "@/components/settings/telegram/text";
import type { TelegramTokenDraft } from "@/components/settings/telegram/use-telegram-token";
import { FieldErrors } from "@/components/ui/field-errors";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { useFormValidation } from "@/lib/form-validation";

export function TelegramTokenForm({
  formId,
  draft,
  text,
  children,
}: {
  formId: string;
  draft: TelegramTokenDraft;
  text: TelegramText;
  children?: ReactNode;
}) {
  const id = useId();
  const validation = useFormValidation();
  return (
    <form
      id={formId}
      {...validation.formProps}
      className="flex flex-col items-start gap-3 py-3"
      onSubmit={(event) =>
        validation.handle(event, () => {
          event.preventDefault();
          void draft.save();
        })
      }
    >
      <FieldErrors errors={validation.errors}>
        <FormField
          label={text("token")}
          htmlFor={id}
          hint={text("token.hint")}
          hintId={`${id}-hint`}
          error={draft.error}
          className="w-full max-w-lg"
        >
          <Input
            id={id}
            type="password"
            autoComplete="off"
            maxLength={256}
            required
            placeholder="123456:ABC-DEF…"
            aria-describedby={`${id}-hint`}
            value={draft.token}
            disabled={draft.busy}
            onChange={(event) => draft.edit(event.target.value)}
          />
        </FormField>
      </FieldErrors>
      {children}
    </form>
  );
}

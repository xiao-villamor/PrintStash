import { useState } from "react";
import type { SnapshotText } from "@/components/settings/snapshots/text";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { PasswordToggle } from "@/components/ui/password-toggle";
import { uiText } from "@/lib/locale";

export function SavedPasswordField({
  id,
  value,
  onChange,
  disabled,
  text,
}: {
  id: string;
  value: string;
  onChange: (value: string) => void;
  disabled: boolean;
  text: SnapshotText;
}) {
  const [visible, setVisible] = useState(false);
  return (
    <FormField htmlFor={id} label={text("password.label")} hint={text("open.passwordHint")}>
      <div className="relative">
        <Input
          id={id}
          type={visible ? "text" : "password"}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          autoComplete="off"
          spellCheck={false}
          disabled={disabled}
          className="pr-10 font-mono"
        />
        <PasswordToggle
          visible={visible}
          onToggle={() => setVisible((shown) => !shown)}
          label={uiText(visible ? "Hide password" : "Show password")}
          controls={id}
        />
      </div>
    </FormField>
  );
}

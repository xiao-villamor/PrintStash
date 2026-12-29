import { useId } from "react";

import { inputClasses } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import type { StartOption, StartOptions } from "@/types/printers";
import { useBambuText } from "./text";

const CHOICES = { "": undefined, on: true, off: false } as const;

function isChoice(value: string): value is keyof typeof CHOICES {
  return value in CHOICES;
}

function shown(enabled: boolean | undefined) {
  if (enabled === undefined) return "";
  return enabled ? "on" : "off";
}

/** One line per option, each on, off or left to the printer. */
export default function StartOptionsField({
  offered,
  chosen,
  onChange,
}: {
  offered: readonly StartOption[];
  chosen: StartOptions;
  onChange: (option: StartOption, enabled: boolean | undefined) => void;
}) {
  const t = useBambuText();
  const id = useId();
  if (!t) return null;
  return (
    <fieldset className="grid gap-2 border-t border-border pt-3" aria-describedby={`${id}-hint`}>
      <legend className="pe-2 text-sm font-semibold">{t("start.title")}</legend>
      {offered.map((option) => (
        <div key={option} className="flex items-center justify-between gap-3 text-sm">
          <label htmlFor={`${id}-${option}`}>{t(`option.${option}`)}</label>
          <select
            id={`${id}-${option}`}
            className={cn(inputClasses, "w-48 shrink-0")}
            value={shown(chosen[option])}
            onChange={({ target: { value } }) => {
              if (isChoice(value)) onChange(option, CHOICES[value]);
            }}
          >
            <option value="">{t("choice.printer")}</option>
            <option value="on">{t("choice.on")}</option>
            <option value="off">{t("choice.off")}</option>
          </select>
        </div>
      ))}
      <p id={`${id}-hint`} className="text-xs text-muted-foreground">
        {t("start.hint")}
      </p>
    </fieldset>
  );
}

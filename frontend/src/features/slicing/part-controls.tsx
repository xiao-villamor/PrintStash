import { RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { SliceOverrides, SliceProfile, SliceSettings } from "@/types/slicing";
import { Control } from "./controls";
import { overrideKeys } from "./part-policy";
import { fields, validSetting } from "./settings";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  profile: SliceProfile;
  inherited: SliceSettings;
  overrides?: SliceOverrides;
  required?: boolean;
  disabled?: boolean;
  change: (overrides: SliceOverrides) => void;
}

export function PartControls({
  text,
  profile,
  inherited,
  overrides = {},
  required,
  disabled,
  change,
}: Props) {
  const values = { ...inherited, ...overrides };
  const resettable = !required || Object.keys(overrides).length > 1;
  return (
    <div className="space-y-2">
      {overrideKeys.map((key) => {
        const setting = fields.find((field) => field.key === key);
        if (!setting) return null;
        const changed = overrides[key] !== undefined;
        const reset = () => {
          const next = { ...overrides };
          delete next[key];
          change(next);
        };
        return (
          <div
            key={key}
            className="grid min-h-8 grid-cols-[8.5rem_minmax(0,1fr)_1.75rem] items-center gap-x-3"
          >
            <span className={changed ? "text-chart-1" : "text-muted-foreground"}>{text(key)}</span>
            <fieldset disabled={disabled} className="min-w-0">
              <Control
                text={text}
                setting={setting}
                profile={profile}
                values={values}
                onChange={(next) => change({ ...overrides, [key]: next[key] })}
              />
            </fieldset>
            {changed && resettable && (
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label={text("resetOne", { name: text(key) })}
                title={text("resetOne", { name: text(key) })}
                onClick={reset}
              >
                <RotateCcw className="size-4" />
              </Button>
            )}
            {setting.kind === "number" && !validSetting(setting, values, profile) && (
              <span role="alert" className="col-span-3 mt-1 text-xs text-destructive">
                {text("integerRange", { min: setting.min, max: setting.max })}
              </span>
            )}
          </div>
        );
      })}
    </div>
  );
}

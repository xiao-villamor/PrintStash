import { Checkbox } from "@/components/ui/checkbox";
import { Input, inputClasses } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import type { ExpertSettings, SliceSettings, SliceProfile } from "@/types/slicing";
import {
  conflictingFans,
  expertGroups,
  expertOptions,
  validExpertValue,
  finiteSetting,
} from "./expert";
import { SettingRow } from "./setting-row";
import type { Group } from "./settings";
import type { SliceText } from "./text";

export function ExpertRows({
  text,
  profile,
  values,
  onChange,
  group,
  filamentCount = 1,
}: {
  filamentCount?: number;
  text: SliceText;
  profile: SliceProfile;
  values: SliceSettings;
  onChange: (values: SliceSettings) => void;
  group: Group;
}) {
  const { expert, ...ordinary } = values;
  const defaults = profile.expert_defaults;
  const effective = { ...defaults, ...expert };
  const options = expertOptions(profile);
  if (!defaults) return null;
  function edit(key: keyof ExpertSettings, value: ExpertSettings[keyof ExpertSettings]) {
    const next = { ...expert };
    if (value === undefined || value === defaults?.[key]) delete next[key];
    else Object.assign(next, { [key]: value });
    onChange(Object.keys(next).length ? { ...ordinary, expert: next } : ordinary);
  }
  return expertGroups[group].map((key) => {
    const value = effective[key];
    if (defaults[key] === undefined || value === undefined) return null;
    const field = options[key];
    const label = text(key);
    const changed = expert?.[key] !== undefined;
    const fanError =
      (key === "fan_min_speed" || key === "fan_max_speed") && conflictingFans(effective);
    const unsupported =
      field.kind === "filament" &&
      finiteSetting(value) &&
      value > (values.enable_support ? filamentCount : 0);
    const error = unsupported
      ? text("supportSlotInvalid")
      : field.kind === "number" && !validExpertValue(field, value)
        ? text(field.step === 1 ? "integerRange" : "range", { min: field.min, max: field.max })
        : fanError && changed
          ? text("fanConflict")
          : undefined;
    return (
      <SettingRow
        key={key}
        text={text}
        label={label}
        error={error}
        hint={key === "inner_wall_acceleration" ? text("inheritAcceleration") : undefined}
        onReset={changed ? () => edit(key, undefined) : undefined}
      >
        {field.kind === "filament" ? (
          <select
            className={cn(inputClasses, "h-8 px-2 py-1")}
            aria-label={label}
            disabled={!values.enable_support && !unsupported}
            value={String(value)}
            aria-invalid={unsupported}
            onChange={(event) => edit(key, Number(event.target.value))}
          >
            <option value="0">{text("supportAutomatic")}</option>
            {unsupported && (
              <option value={String(value)} disabled>
                {text("slotName", { number: String(value) })}
              </option>
            )}
            {values.enable_support &&
              Array.from({ length: filamentCount }, (_, i) => (
                <option value={i + 1} key={i}>
                  {text("slotName", { number: i + 1 })}
                </option>
              ))}
          </select>
        ) : field.kind === "number" ? (
          <div className="flex items-center gap-2">
            <Input
              type="number"
              aria-label={label}
              required
              aria-invalid={Boolean(error) || fanError}
              value={finiteSetting(value) ? value : ""}
              className="h-8 w-22 px-2 py-1 font-mono"
              min={field.inherit ? 0 : field.min}
              max={field.max}
              step={field.step}
              onChange={(event) => edit(key, event.target.valueAsNumber)}
            />
            {field.unit && <span className="text-muted-foreground">{field.unit}</span>}
          </div>
        ) : field.kind === "flag" ? (
          <Checkbox
            ariaLabel={label}
            checked={value === true}
            onChange={(next) => edit(key, next)}
          />
        ) : (
          <select
            className={cn(inputClasses, "h-8 px-2 py-1")}
            aria-label={label}
            value={String(value)}
            onChange={(event) => {
              const next = field.choices.find((choice) => choice === event.target.value);
              if (next !== undefined) edit(key, next);
            }}
          >
            {field.choices.map((choice) => (
              <option value={choice} key={choice}>
                {text(choice === "top" ? "ironTop" : choice)}
              </option>
            ))}
          </select>
        )}
      </SettingRow>
    );
  });
}

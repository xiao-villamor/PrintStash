import { useState } from "react";
import { RotateCcw } from "lucide-react";
import { InspectorSection } from "@/components/model-detail/inspector-section";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input, inputClasses } from "@/components/ui/input";
import { Segmented } from "@/components/ui/segmented";
import { usePersisted } from "@/lib/use-persisted";
import { PrintGoals, SupportMode } from "./simple-settings";
import { TabBar } from "@/components/ui/tabs";
import { formatNumber } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { SliceProfile, SliceSettings } from "@/types/slicing";
import type { SliceText } from "./text";
import {
  fields,
  groups,
  settings,
  validSetting,
  type Group,
  type ProcessSetting,
} from "./settings";

interface ProcessProps {
  text: SliceText;
  profile: SliceProfile;
  plateNumber: number | null;
  values: SliceSettings;
  onChange: (values: SliceSettings) => void;
}

function Control({
  text,
  setting,
  profile,
  values,
  onChange,
}: Pick<ProcessProps, "text" | "profile" | "values" | "onChange"> & { setting: ProcessSetting }) {
  const key = setting.key;
  const label = text(key);
  if (setting.kind === "flag") {
    return (
      <Checkbox
        checked={values[setting.key]}
        ariaLabel={label}
        onChange={(checked) => onChange({ ...values, [key]: checked })}
      />
    );
  }
  if (setting.kind === "number") {
    const value = values[setting.key];
    return (
      <div className="flex items-center gap-2">
        <Input
          aria-label={label}
          type="number"
          className="h-8 w-22 px-2 py-1 font-mono"
          value={Number.isFinite(value) ? value : ""}
          min={setting.min}
          max={setting.max}
          step={key === "brim_width" ? "any" : 1}
          required
          aria-invalid={!validSetting(setting, values, profile)}
          onChange={(event) => onChange({ ...values, [key]: event.target.valueAsNumber })}
        />
        {setting.unit && <span className="text-muted-foreground">{setting.unit}</span>}
      </div>
    );
  }
  return (
    <select
      aria-label={label}
      className={cn(inputClasses, "h-8 px-2 py-1")}
      value={values[setting.key]}
      aria-invalid={!validSetting(setting, values, profile)}
      onChange={(event) => {
        const choices = setting.kind === "height" ? profile.layer_heights_mm : setting.choices;
        const next = choices.find((choice) => String(choice) === event.target.value);
        if (next !== undefined) onChange({ ...values, [key]: next });
      }}
    >
      {setting.kind === "height" && !profile.layer_heights_mm.includes(values.layer_height) && (
        <option value={values.layer_height} disabled>
          {text("heightNotAvailable", { value: formatNumber(values.layer_height) })}
        </option>
      )}
      {setting.kind === "height"
        ? profile.layer_heights_mm.map((value) => (
            <option key={value} value={value}>
              {text("millimeters", { value: formatNumber(value, { minimumFractionDigits: 2 }) })}
            </option>
          ))
        : setting.choices.map((value) => (
            <option key={value} value={value}>
              {text(value)}
            </option>
          ))}
    </select>
  );
}

type Detail = "simple" | "advanced";
const storageKey = "printstash.slicing.detail";

function readDetail(): Detail {
  try {
    return localStorage.getItem(storageKey) === "advanced" ? "advanced" : "simple";
  } catch {
    return "simple";
  }
}

const basic = fields.filter(
  ({ key }) => key === "layer_height" || key === "wall_loops" || key === "sparse_infill_density",
);

function SettingRows(props: ProcessProps & { visible: ProcessSetting[] }) {
  const { visible, text, profile, values, onChange } = props;
  const { defaults } = profile;
  return (
    <>
      {visible.map((setting) => {
        const { key } = setting;
        const changed = values[key] !== defaults[key];
        return (
          <div
            key={key}
            className="grid min-h-8 grid-cols-[8.5rem_minmax(0,1fr)_1.75rem] items-center gap-x-3"
          >
            <span className={changed ? "text-chart-1" : "text-muted-foreground"}>{text(key)}</span>
            <Control {...props} setting={setting} />
            {changed && (
              <Button
                size="sm"
                className="size-7 p-0"
                variant="ghost"
                aria-label={text("resetOne", { name: text(key) })}
                title={text("resetOne", { name: text(key) })}
                onClick={() => onChange({ ...values, [key]: defaults[key] })}
              >
                <RotateCcw className="size-4" />
              </Button>
            )}
            {setting.kind === "number" && !validSetting(setting, values, profile) && (
              <span role="alert" className="col-span-3 mt-1 text-xs text-destructive">
                {text(setting.key === "brim_width" ? "range" : "integerRange", {
                  min: setting.min,
                  max: setting.max,
                })}
              </span>
            )}
          </div>
        );
      })}
    </>
  );
}

export function Controls(props: ProcessProps) {
  const { text, profile, values, onChange, plateNumber } = props;
  const [detail, setDetail] = useState(readDetail);
  const [active, setActive] = useState<Group>("quality");
  usePersisted("local", storageKey, detail);
  const simple = detail === "simple";
  const { defaults } = profile;
  const changed = fields.filter((field) => values[field.key] !== defaults[field.key]);
  const advancedEdits = changed.filter(
    (field) =>
      !basic.includes(field) && field.key !== "enable_support" && field.key !== "support_type",
  ).length;
  const tabs = groups.map((key) => {
    const count = settings[key].filter((field) => values[field.key] !== defaults[field.key]).length;
    return { key, label: count ? text("changes", { name: text(key), count }) : text(key) };
  });
  return (
    <InspectorSection
      title={plateNumber ? text("plateSettings", { number: plateNumber }) : text("processSettings")}
      actions={
        <Segmented<Detail>
          label={text("detailLevel")}
          value={detail}
          onChange={setDetail}
          options={[
            { value: "simple", label: text("simple") },
            { value: "advanced", label: text("advanced") },
          ]}
        />
      }
    >
      <div>
        {simple ? (
          <div className="space-y-3 pt-1.5">
            <PrintGoals {...props} />
            <div className="space-y-2 px-1">
              <SettingRows {...props} visible={basic} />
            </div>
            <SupportMode {...props} />
          </div>
        ) : (
          <>
            <TabBar
              variant="section"
              label={text("processSettings")}
              className="mx-0 justify-between gap-0 border-y"
              tabs={tabs}
              active={active}
              onChange={setActive}
            />
            <section className="space-y-2 px-1 pt-3" aria-label={text(active)}>
              <SettingRows {...props} visible={settings[active]} />
            </section>
          </>
        )}
        <div className="mt-3 flex min-h-8 flex-wrap items-center justify-between gap-x-1 ps-1">
          <div className="space-y-1 text-xs text-muted-foreground">
            {(simple || active === "quality") && (
              <p>
                {text("firstLayer", {
                  height: formatNumber(profile.initial_layer_height_mm, {
                    minimumFractionDigits: 2,
                  }),
                })}
              </p>
            )}
            {simple && advancedEdits > 0 && (
              <p>{text("advancedEdits", { count: advancedEdits })}</p>
            )}
          </div>
          {changed.length > 0 && (
            <Button variant="ghost" size="sm" onClick={() => onChange(defaults)}>
              {text("changes", { name: text("reset"), count: changed.length })}
            </Button>
          )}
        </div>
      </div>
    </InspectorSection>
  );
}

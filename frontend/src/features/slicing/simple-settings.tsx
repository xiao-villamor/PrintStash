import { useId } from "react";
import { RadioOption } from "@/components/ui/radio-option";
import { Segmented } from "@/components/ui/segmented";
import { goalLabels, type PrintGoal } from "./recipe";
import type { SliceProfile, SliceSettings } from "@/types/slicing";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  values: SliceSettings;
  onChange: (values: SliceSettings) => void;
}

type Goal = {
  key: "draftGoal" | "standardGoal" | "fineGoal" | "strongGoal";
  settings: PrintGoal;
};

function goals(profile: SliceProfile) {
  const { defaults, layer_heights_mm: heights } = profile;
  const normal = profile.nozzle_mm === 0.6 ? 0.24 : 0.2;
  const standard = heights.includes(normal) ? normal : defaults.layer_height;
  const { wall_loops, sparse_infill_density } = defaults;
  const speed = heights.findLast((height) => height > standard);
  const fine = heights.findLast((height) => height < standard);
  const list: Goal[] = [];
  function add(key: Goal["key"], layer_height: SliceSettings["layer_height"]) {
    list.push({ key, settings: { layer_height, wall_loops, sparse_infill_density } });
  }
  if (speed) add("draftGoal", speed);
  add("standardGoal", standard);
  if (fine) add("fineGoal", fine);
  if (wall_loops < 4 || sparse_infill_density < 25)
    list.push({
      key: "strongGoal",
      settings: {
        layer_height: standard,
        wall_loops: Math.max(4, wall_loops),
        sparse_infill_density: Math.max(25, sparse_infill_density),
      },
    });
  return list;
}

export function PrintGoals({ profile, text, values, onChange }: Props & { profile: SliceProfile }) {
  const name = useId();
  const options = goals(profile);
  if (options.length < 2) return null;
  const active = options.find(
    ({ settings }) =>
      settings.layer_height === values.layer_height &&
      settings.wall_loops === values.wall_loops &&
      settings.sparse_infill_density === values.sparse_infill_density,
  );
  return (
    <fieldset className="min-w-0">
      <legend className="mb-1.5 flex w-full items-center justify-between gap-2 px-1 text-sm">
        {text("printGoal")}
        {!active && <span className="text-xs text-muted-foreground">{text("customGoal")}</span>}
      </legend>
      <div className="grid grid-cols-2 gap-1">
        {options.map(({ key, settings }) => {
          const { height, walls, label } = goalLabels(settings, text);
          return (
            <RadioOption
              key={key}
              name={name}
              value={key}
              checked={active?.key === key}
              onChange={() => onChange({ ...values, ...settings })}
            >
              <span className="flex flex-wrap items-baseline justify-between gap-x-1" title={label}>
                <span className="font-medium">{text(key)}</span>
                <span className="text-xs text-muted-foreground tabular-nums">
                  {key === "strongGoal" ? walls : height}
                </span>
              </span>
            </RadioOption>
          );
        })}
      </div>
    </fieldset>
  );
}

type Support = "off" | SliceSettings["support_type"];

export function SupportMode({ text, values, onChange }: Props) {
  return (
    <div className="flex flex-wrap items-center gap-3 px-1">
      <span className="w-34 text-muted-foreground">{text("supportMode")}</span>
      <Segmented<Support>
        label={text("supportMode")}
        value={values.enable_support ? values.support_type : "off"}
        options={[
          { value: "off", label: text("supportOff") },
          { value: "normal(auto)", label: text("supportNormal") },
          { value: "tree(auto)", label: text("supportTree") },
        ]}
        onChange={(mode) => {
          const current = values.enable_support ? values.support_type : "off";
          if (mode === current) return;
          onChange(
            mode === "off"
              ? { ...values, enable_support: false }
              : { ...values, enable_support: true, support_type: mode },
          );
        }}
      />
    </div>
  );
}

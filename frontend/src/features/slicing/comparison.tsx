import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { formatDuration, formatGrams, formatNumber } from "@/lib/format";
import { formatMoney } from "@/lib/currency";
import { formatEnergy } from "@/lib/electricity";
import type { FileRead } from "@/types";
import { expertOptions, expertGroups, finiteSetting } from "./expert";
import type {
  ColorRange,
  ExpertSettings,
  SliceModifier,
  SupportRange,
  SliceComparison,
  SliceResult,
  SliceSettings,
  SliceStatus,
} from "@/types/slicing";
import { fields, type ProcessSetting } from "./settings";
import { inputFields, priceFields, priceInputs } from "./costs";
import type { SliceText } from "./text";

type Row = [string, string, string, string?];
function signed(value: number) {
  return formatNumber(value, { signDisplay: "exceptZero", maximumFractionDigits: 2 });
}

function duration(text: SliceText, value: number) {
  if (Math.abs(value) < 60) return text("seconds", { value: signed(value) });
  return text(value < 0 ? "faster" : "slower", {
    value: formatDuration(Math.round(Math.abs(value))),
  });
}

function setting(
  text: SliceText,
  field: ProcessSetting,
  left: SliceSettings,
  right: SliceSettings,
): Row {
  const name = text(field.key);
  if (field.kind === "flag") {
    return [
      name,
      text(left[field.key] ? "active" : "inactive"),
      text(right[field.key] ? "active" : "inactive"),
    ];
  }
  if (field.kind === "select") {
    return [name, text(left[field.key]), text(right[field.key])];
  }
  const unit = field.kind === "height" ? "mm" : field.unit;
  function show(value: number, delta = false) {
    const number = delta
      ? signed(value)
      : formatNumber(value, { minimumFractionDigits: field.kind === "height" ? 2 : 0 });
    switch (unit) {
      case "mm":
        return text("millimeters", { value: number });
      case "mm/s":
        return text("speedUnit", { value: number });
      case "%":
        return delta ? text("percentagePoints", { value: number }) : number + "%";
      case "°":
        return number + "°";
      case undefined:
        return number;
    }
  }
  return [
    name,
    show(left[field.key]),
    show(right[field.key]),
    show(right[field.key] - left[field.key], true),
  ];
}

function moneyDelta(amount: number | null, currency: string) {
  if (amount === null) return "—";
  return (amount > 0 ? "+" : "") + formatMoney(amount, currency);
}

function batchCosts(text: SliceText, left: SliceResult, right: SliceResult): Row[] {
  const a = left.cost;
  const b = right.cost;
  function money(
    label: string,
    key: "material" | "electricity" | "machine" | "failure_allowance",
  ): Row {
    const first = a[key],
      second = b[key];
    return [
      label,
      formatMoney(first, a.currency),
      formatMoney(second, b.currency),
      first === null || second === null || a.currency !== b.currency
        ? "—"
        : moneyDelta(second - first, b.currency),
    ];
  }
  return [
    ...priceFields.map(([label, key]) => money(text(label), key)),
    [
      text("energy"),
      a.energy_kwh === null ? "—" : formatEnergy(a.energy_kwh),
      b.energy_kwh === null ? "—" : formatEnergy(b.energy_kwh),
    ],
  ];
}

interface Identity {
  name: string;
  id: string;
  digest: string;
}

function identity(label: string, a: Identity, b: Identity): Row {
  function describe(item: Identity, other: Identity) {
    if (item.name !== other.name) return item.name;
    if (item.id !== other.id) return item.name + " · " + item.id;
    if (item.digest === other.digest) return item.name;
    const prefix = item.digest.slice(0, 12);
    return item.name + " · " + (other.digest.startsWith(prefix) ? item.digest : prefix);
  }
  return [label, describe(a, b), describe(b, a)];
}

function profileRows(
  text: SliceText,
  { left, right }: SliceComparison,
  files: FileRead[],
  expanded: boolean,
) {
  function source(status: SliceStatus): Identity {
    const file = files.find(
      (item) =>
        item.model_id === status.model_id &&
        item.design_version_id === status.design_version_id &&
        item.id === status.source_file_id,
    );
    const name = file?.original_filename ?? status.plan.source_sha256.slice(0, 12);
    return {
      name:
        left.model_id === right.model_id
          ? name
          : text("linkedModel", { number: status.model_id }) + " · " + name,
      id: "#" + status.source_file_id,
      digest: status.plan.source_sha256,
    };
  }
  function engine({ plan }: SliceStatus): Identity {
    return {
      name: plan.engine.name + " " + plan.engine.version,
      id: plan.engine.id,
      digest: plan.engine.binary_sha256,
    };
  }
  const a = left.plan.profile;
  const b = right.plan.profile;
  const rows: Row[] = [
    identity(text("sourceLabel"), source(left), source(right)),
    identity(text("engine"), engine(left), engine(right)),
    identity(
      text("profile"),
      { name: a.id, id: a.id, digest: a.sha256 },
      { name: b.id, id: b.id, digest: b.sha256 },
    ),
    [text("machine"), a.machine, b.machine],
    [
      text("nozzle"),
      text("millimeters", { value: formatNumber(a.nozzle_mm) }),
      text("millimeters", { value: formatNumber(b.nozzle_mm) }),
    ],
    [text("filament"), a.filament, b.filament],
    [text("process"), a.process, b.process],
  ];
  return rows.filter(([, first, second]) => expanded || first !== second);
}

function DetailsToggle({
  label,
  expanded,
  toggle,
}: {
  label: string;
  expanded: boolean;
  toggle: () => void;
}) {
  return (
    <Button variant="ghost" size="sm" className="text-xs" aria-expanded={expanded} onClick={toggle}>
      {expanded ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
      {label}
    </Button>
  );
}

function objectLabel(text: SliceText, previous: number | null, current: number | null) {
  const label = (number: number | null) =>
    number === null ? "—" : text("objectNumber", { number });
  return previous === current ? label(current) : label(previous) + " → " + label(current);
}

function placement(status: SliceStatus, number: number | null, text: SliceText) {
  if (number === null) return "—";
  const piece = status.plan.configuration.objects[number - 1];
  const { x, y, rx, ry, rz, scale } = piece;
  return text("poseText", {
    x: formatNumber(x),
    y: formatNumber(y),
    rx: formatNumber(rx),
    ry: formatNumber(ry),
    rz: formatNumber(rz),
    scale: formatNumber(scale),
  });
}

function changedPaint(
  text: SliceText,
  first: (SupportRange | ColorRange)[],
  second: (SupportRange | ColorRange)[],
): [string, string] {
  const count = Math.max(first.length, second.length);
  let index = 0;
  while (index < count && sameMark(first[index], second[index])) index++;
  function describe(ranges: (SupportRange | ColorRange)[]) {
    const current = ranges[index];
    if (!current) return "—";
    const mode =
      "filament" in current
        ? text("slotName", { number: current.filament })
        : text(current.mode === "block" ? "paintBlock" : "paintEnforce");
    const start = formatNumber(current.first + 1);
    const end = formatNumber(current.last + 1);
    const ids = start === end ? "#" + start : "#" + start + "–" + end;
    const total = ranges.reduce((sum, range) => sum + range.last - range.first + 1, 0);
    return [mode, ids, text("paintCount", { count: total })].join(" · ");
  }
  return [describe(first), describe(second)];
}

function sameMark(a?: SupportRange | ColorRange, b?: SupportRange | ColorRange) {
  if (!a || !b || a.first !== b.first || a.last !== b.last) return false;
  return "filament" in a
    ? "filament" in b && a.filament === b.filament
    : "mode" in b && a.mode === b.mode;
}

function modifierValue(text: SliceText, status: SliceStatus, box?: SliceModifier) {
  if (!box) return "—";
  const { settings } = status.plan.configuration;
  const effective = { ...settings, ...box.overrides };
  const labels = fields.flatMap((field) => {
    if (!box.overrides || !(field.key in box.overrides)) return [];
    const [label, value] = setting(text, field, effective, effective);
    return [label + " " + value];
  });
  return [
    text(box.kind),
    text("dimensions", {
      x: formatNumber(box.width),
      y: formatNumber(box.depth),
      z: formatNumber(box.height),
    }),
    text("objectCoordinates", {
      x: formatNumber(box.x),
      y: formatNumber(box.y),
      z: formatNumber(box.z),
    }),
    ...labels,
  ].join(" · ");
}

function objectRows(text: SliceText, { changed_objects, left, right }: SliceComparison) {
  const rows: Row[] = [];
  for (const change of changed_objects) {
    const previous = change.previous_number ?? change.number;
    const name = objectLabel(text, previous, change.number) + " · ";
    const a = left.plan.configuration.objects[previous - 1];
    const b = right.plan.configuration.objects[change.number - 1];
    for (const key of change.fields) {
      switch (key) {
        case "filament":
          rows.push([
            name + text("partObjectFilament"),
            text("slotName", { number: a.filament ?? 1 }),
            text("slotName", { number: b.filament ?? 1 }),
          ]);
          break;
        case "colors":
        case "supports":
          rows.push([
            name +
              text("partPaint") +
              " · " +
              text(key === "colors" ? "paintColor" : "supportMode"),
            ...changedPaint(text, a[key] ?? [], b[key] ?? []),
          ]);
          break;
        case "modifiers": {
          const count = Math.max(a.modifiers?.length ?? 0, b.modifiers?.length ?? 0);
          for (let box = 0; box < count; box++) {
            const before = modifierValue(text, left, a.modifiers?.[box]);
            const after = modifierValue(text, right, b.modifiers?.[box]);
            if (before !== after)
              rows.push([
                name + text("partModifiers") + " · " + formatNumber(box + 1),
                before,
                after,
              ]);
          }
          break;
        }
        default: {
          const field = fields.find((item) => item.key === key);
          if (!field) continue;
          const [label, one, two, delta] = setting(
            text,
            field,
            { ...left.plan.configuration.settings, ...a.overrides },
            { ...right.plan.configuration.settings, ...b.overrides },
          );
          rows.push([
            name + label,
            a.overrides?.[key] === undefined ? text("plateDefault", { value: one }) : one,
            b.overrides?.[key] === undefined ? text("plateDefault", { value: two }) : two,
            delta,
          ]);
        }
      }
    }
  }
  return rows;
}

function expertRows(text: SliceText, { left, right, changed_settings }: SliceComparison): Row[] {
  const options = expertOptions(left.plan.profile);
  function show(entry: SliceStatus, key: keyof ExpertSettings) {
    const value =
      entry.plan.configuration.settings.expert?.[key] ?? entry.plan.profile.expert_defaults?.[key];
    if (value === undefined) return "—";
    const field = options[key];
    if (field.kind === "flag") return text(value === true ? "active" : "inactive");
    if (field.kind === "select") {
      const choice = field.choices.find((item) => item === value);
      return choice === undefined ? "—" : text(choice === "top" ? "ironTop" : choice);
    }
    if (!finiteSetting(value)) return "—";
    if (field.kind === "filament")
      return value === 0 ? text("supportAutomatic") : text("slotName", { number: value });
    const unit = field.unit;
    return formatNumber(value) + (unit === "%" ? "%" : unit ? " " + unit : "");
  }
  return Object.values(expertGroups)
    .flat()
    .filter((key) => changed_settings.includes(key))
    .map((key) => [text(key), show(left, key), show(right, key)]);
}

function filamentRows(
  text: SliceText,
  { left, right, filament_grams_delta }: SliceComparison,
): Row[] {
  const count = Math.max(
    left.plan.configuration.filaments?.length ?? 0,
    right.plan.configuration.filaments?.length ?? 0,
  );
  return Array.from({ length: count }, (_, index) => {
    function slot(entry: SliceStatus) {
      const current = entry.plan.configuration.filaments?.[index];
      if (!current) return "—";
      const grams = entry.result?.filament_grams?.[index];
      const target = index === 0 ? entry.plan.target : entry.plan.additional_materials?.[index - 1];
      const name = target?.feed?.spool_name ?? target?.filament?.name;
      return [current.color, name, grams === undefined ? null : formatGrams(grams)]
        .filter(Boolean)
        .join(" · ");
    }
    const delta = filament_grams_delta?.[index];
    return [
      text("slotName", { number: index + 1 }),
      slot(left),
      slot(right),
      delta == null ? "—" : text("grams", { value: signed(delta) }),
    ];
  });
}

export function Differences({
  text,
  comparison,
  files,
}: {
  text: SliceText;
  comparison: SliceComparison;
  files: FileRead[];
}) {
  const [detail, setDetail] = useState(false);
  const [profile, setProfile] = useState(false);
  const { left, right, changed_settings, seconds_delta, grams_delta, cost_delta } = comparison;
  const a = left.result,
    b = right.result;
  if (!a || !b) return <p>{text("noResults")}</p>;
  const settings = fields.filter((field) => changed_settings.includes(field.key));
  const firstInputs = priceInputs(left.plan.target);
  const secondInputs = priceInputs(right.plan.target);
  const inputs = inputFields
    .filter((key) => firstInputs[key] || secondInputs[key])
    .map((key): Row => [text(key), firstInputs[key] ?? "—", secondInputs[key] ?? "—"]);
  const rows: Row[] = [
    [
      text("duration"),
      formatDuration(a.seconds),
      formatDuration(b.seconds),
      duration(text, seconds_delta),
    ],
    [
      text("material"),
      formatGrams(a.grams),
      formatGrams(b.grams),
      text("grams", { value: signed(grams_delta) }),
    ],
    ...filamentRows(text, comparison),
    [
      text("layerTotal"),
      formatNumber(a.layers),
      formatNumber(b.layers),
      signed(b.layers - a.layers),
    ],
    [
      text("total"),
      formatMoney(a.cost.total, a.cost.currency),
      formatMoney(b.cost.total, b.cost.currency),
      moneyDelta(cost_delta, b.cost.currency),
    ],
    ...(detail ? [...inputs, ...batchCosts(text, a, b)] : []),
    ...profileRows(text, comparison, files, profile),
    ...expertRows(text, comparison),
    ...objectRows(text, comparison),
    ...settings.map((field) =>
      setting(text, field, left.plan.configuration.settings, right.plan.configuration.settings),
    ),
  ];
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-x-1 gap-y-2 text-xs text-muted-foreground">
        <p className="me-auto">{text("compareNote")}</p>
        <DetailsToggle
          label={text("profile")}
          expanded={profile}
          toggle={() => setProfile(!profile)}
        />
        <DetailsToggle
          label={text("costDetails")}
          expanded={detail}
          toggle={() => setDetail(!detail)}
        />
      </div>
      <table
        aria-label={text("compare")}
        className="w-full table-fixed text-start text-sm tabular-nums [&_td]:p-2 [&_th]:p-2 [&_th]:text-start [&_th]:font-medium"
      >
        <thead>
          <tr className="border-b text-muted-foreground">
            <th>{text("measure")}</th>
            <th>{text("before")}</th>
            <th>{text("after")}</th>
            <th>{text("delta")}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([key, first, second, delta]) => (
            <tr key={key} className="border-b wrap-anywhere">
              <th scope="row">{key}</th>
              <td>{first}</td>
              <td>{second}</td>
              <td>{delta}</td>
            </tr>
          ))}
        </tbody>
        {comparison.placement_changed && (
          <tbody>
            <tr>
              <th colSpan={4} className="text-muted-foreground">
                {text("poseCaption")}
              </th>
            </tr>
            {comparison.placement_pairs.map(({ previous_number, number }) => (
              <tr
                className="border-b wrap-anywhere"
                key={String(previous_number) + "-" + String(number)}
              >
                <th scope="row">{objectLabel(text, previous_number, number)}</th>
                <td>{placement(left, previous_number, text)}</td>
                <td>{placement(right, number, text)}</td>
                <td />
              </tr>
            ))}
          </tbody>
        )}
      </table>
      {comparison.artifact_changed && <p>{text("sourceChanged")}</p>}
      {!comparison.artifact_changed && comparison.source_changed && <p>{text("partsChanged")}</p>}
      {comparison.placement_changed && <p>{text("placementChanged")}</p>}
      {comparison.profile_changed && <p>{text("profileChanged")}</p>}
      {cost_delta === null && (
        <p className="text-xs text-muted-foreground">{text("costCompare")}</p>
      )}
    </div>
  );
}

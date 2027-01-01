import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { formatNumber } from "@/lib/format";
import type { SliceProfile } from "@/types/slicing";
import type { Captured } from "./captured";
import { expertGroups, expertOptions } from "./expert";
import type { PresetPreferences } from "./preset-preferences";
import { importPreset, type PresetReview } from "./preset-process";
import { maxPresetName, presetFile, PresetError, type PresetFailure } from "./preset-source";
import { fields, groups } from "./settings";
import type { SliceText } from "./text";

interface Props {
  profiles: SliceProfile[];
  profile: SliceProfile;
  text: SliceText;
  preferences: PresetPreferences;
  apply: (capture: Captured) => void;
}

function changes({ settings, profile }: Captured, text: SliceText) {
  const values: { label: string; value: string }[] = [];
  for (const field of fields) {
    if (settings[field.key] === profile.defaults[field.key]) continue;
    const label = text(field.key);
    switch (field.kind) {
      case "flag":
        values.push({ label, value: text(settings[field.key] ? "active" : "inactive") });
        break;
      case "select":
        values.push({ label, value: text(settings[field.key]) });
        break;
      case "height":
        values.push({
          label,
          value: text("millimeters", {
            value: formatNumber(settings[field.key], { minimumFractionDigits: 2 }),
          }),
        });
        break;
      case "number":
        values.push({
          label,
          value: formatNumber(settings[field.key]) + (field.unit ? " " + field.unit : ""),
        });
        break;
    }
  }
  if (!settings.expert) return values;
  const options = expertOptions(profile);
  for (const group of groups) {
    for (const key of expertGroups[group]) {
      const raw = settings.expert[key];
      if (raw === undefined) continue;
      const field = options[key];
      let value: string;
      if (field.kind === "flag") {
        value = text(raw === true ? "active" : "inactive");
      } else if (field.kind === "filament") {
        value = raw === 0 ? text("supportAutomatic") : text("slotName", { number: Number(raw) });
      } else if (field.kind === "select") {
        const choice = field.choices.find((item) => item === raw);
        if (!choice) throw new PresetError("presetUnsupported");
        value = text(choice === "top" ? "ironTop" : choice);
      } else {
        value = formatNumber(Number(raw)) + (field.unit ? " " + field.unit : "");
      }
      values.push({ label: text(key), value });
    }
  }
  return values;
}

function Review({
  review,
  text,
  preferences,
  apply,
}: Pick<Props, "text" | "preferences" | "apply"> & { review: PresetReview }) {
  const { capture } = review.preset;
  const { profile } = capture;
  const [name, setName] = useState(capture.name);
  const [skip, setSkip] = useState(false);
  const [inherit, setInherit] = useState(false);
  const values = changes(capture, text);
  const allowed =
    Boolean(name.trim()) && (!review.unknownKeys.length || skip) && (!review.needsBase || inherit);
  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (!allowed) return;
        const result = preferences.change({ ...capture, name });
        if (result?.preset) apply(result.preset.capture);
      }}
    >
      <label className="block space-y-1">
        <span className="field-label">{text("presetName")}</span>
        <Input
          aria-label={text("presetName")}
          maxLength={maxPresetName}
          value={name}
          required
          onChange={(event) => {
            preferences.clear();
            setName(event.currentTarget.value);
          }}
        />
      </label>
      <div className="space-y-1">
        <p className="field-label">{text("presetBase")}</p>
        <p className="text-sm">
          {profile.process} · {profile.filament}
        </p>
        <p className="text-xs text-muted-foreground" title={profile.sha256}>
          {profile.machine} · {profile.id}
        </p>
      </div>
      {review.needsBase && (
        <label className="flex items-center gap-2 text-sm">
          <Checkbox checked={inherit} onChange={setInherit} ariaLabel={text("presetInherit")} />
          {text("presetInherit")}
        </label>
      )}
      {values.length ? (
        <div>
          <p className="field-label mb-1">{text("presetValues")}</p>
          <dl className="max-h-44 divide-y overflow-y-auto pe-1 text-sm">
            {values.map(({ label, value }) => (
              <div key={label} className="flex items-baseline justify-between gap-3 py-1">
                <dt>{label}</dt>
                <dd className="text-end font-mono text-xs">{value}</dd>
              </div>
            ))}
          </dl>
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">{text("presetBaseOnly")}</p>
      )}
      {review.unknownKeys.length > 0 && (
        <div className="space-y-2">
          <p className="text-sm">{text("presetUnknown")}</p>
          <ul className="max-h-32 overflow-y-auto font-mono text-xs text-muted-foreground">
            {review.unknownKeys.map((key) => (
              <li className="wrap-anywhere" key={key}>
                {key}
              </li>
            ))}
          </ul>
          <label className="flex items-center gap-2 text-sm">
            <Checkbox checked={skip} onChange={setSkip} ariaLabel={text("presetIgnore")} />
            {text("presetIgnore")}
          </label>
        </div>
      )}
      <div className="flex justify-end">
        <Button type="submit" disabled={!allowed}>
          {text("presetApply")}
        </Button>
      </div>
    </form>
  );
}

export function ImportPreset({ profile, profiles, text, preferences, apply }: Props) {
  const [review, setReview] = useState<PresetReview | null>(null);
  const [error, setError] = useState<PresetFailure | null>(null);
  const [reading, setReading] = useState(false);
  const [fileNumber, setFileNumber] = useState(0);
  async function choose(file: File) {
    preferences.clear();
    setError(null);
    setReview(null);
    setFileNumber((value) => value + 1);
    setReading(true);
    try {
      const raw = await presetFile(file);
      setReview(importPreset(raw, profiles, profile));
    } catch (cause) {
      setError(cause instanceof PresetError ? cause.code : "presetInvalid");
    } finally {
      setReading(false);
    }
  }
  return (
    <div className="space-y-3">
      <p className="text-sm text-muted-foreground">{text("presetFileHint")}</p>
      <Input
        type="file"
        accept=".json,application/json"
        aria-label={text("presetFile")}
        disabled={reading}
        onChange={(event) => {
          const file = event.currentTarget.files?.[0];
          event.currentTarget.value = "";
          if (file) void choose(file);
        }}
      />
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {text(error)}
        </p>
      )}
      {review && (
        <Review
          key={fileNumber}
          review={review}
          text={text}
          preferences={preferences}
          apply={apply}
        />
      )}
    </div>
  );
}

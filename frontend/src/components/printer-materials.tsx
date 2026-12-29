"use client";

import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { useId, useState } from "react";
import { createPortal } from "react-dom";
import { Modal } from "@/components/ui/modal";
import { SpoolPicker } from "@/components/spool-picker";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import "./printer-detail-content.css";

import { usePrinterMaterials } from "@/features/printers/materials";
import {
  stationSpoolReference,
  spoolDisplayColor,
  spoolIdentityLabel,
  DEFAULT_FILAMENT_HEX,
} from "@/features/printers/spool-display";
import { chooseSpool, currentSpool, type SpoolChoice } from "@/features/printers/spool-plan";
import { useAuth } from "@/lib/auth-context";
import { parseApiError } from "@/lib/errors";
import { isSpoolSelectionTargetChanged, spoolmanErrorMessage } from "@/lib/spoolman-failures";
import { ErrorState } from "@/components/ui/error-state";
import { useSpoolmanStatus, useSpools } from "@/lib/queries";
import { toast } from "@/lib/toast";
import type { MaterialSlotRead, PrinterMaterialStateRead, PrinterRead } from "@/types";
import { Button } from "@/components/ui/button";
import { Input, inputClasses } from "@/components/ui/input";
import {
  MoonrakerSpoolReference,
  SlotObservationTime,
} from "@/components/printer-material-observation";
import { MachineMaterials } from "@/components/printer-machine";
import { MissingReading } from "@/components/ui/missing-reading";
import { Skeleton } from "@/components/ui/skeleton";

const selectClassName = inputClasses;

/** Whether a manual feed is loaded with filament, known empty, or unreported. */
type SlotState = "loaded" | "empty" | "unknown";

const noSpool = { spool_id: null, spool_name: null, spool_filament_id: null };

type DraftSlot = {
  slot_key: string;
  tool_key: string | null;
  label: string;
  state: SlotState;
  material_type: string;
  material_brand: string;
  color_hex: string | null;
} & Pick<MaterialSlotRead, "spool_id" | "spool_name" | "spool_filament_id">;

type MaterialField = "material_type" | "material_brand" | "color_hex";
type PendingSpool = {
  choice: SpoolChoice & { spool_selection_target: string };
  material: Pick<DraftSlot, MaterialField>;
};

function safeCatalogText(value: string | null, limit: number): string {
  const text = value?.trim() ?? "";
  return Array.from(text).length <= limit ? text : "";
}

function fromSlot(
  slot: Pick<
    MaterialSlotRead,
    | "slot_key"
    | "tool_key"
    | "label"
    | "state"
    | MaterialField
    | "spool_id"
    | "spool_name"
    | "spool_filament_id"
  >,
): DraftSlot {
  return {
    slot_key: slot.slot_key,
    tool_key: slot.tool_key,
    label: slot.label,
    state: slot.state,
    material_type: slot.material_type ?? "",
    material_brand: slot.material_brand ?? "",
    color_hex: slot.color_hex,
    spool_id: slot.spool_id,
    spool_name: slot.spool_name,
    spool_filament_id: slot.spool_filament_id,
  };
}

/** Decode the `<select>` value back into the feed state; anything else is unreported. */
function parseSlotState(value: string): SlotState {
  if (value === "loaded") return "loaded";
  if (value === "empty") return "empty";
  return "unknown";
}

// Provider feeds the printer desk draws as banks of trays or slots.
const BANKED_SOURCES = new Set<MaterialSlotRead["source"]>([
  "bambu_ams",
  "qidi_box",
  "creality_cfs",
  "snapmaker_u1",
  "happy_hare",
  "moonraker_lanes",
  "flashforge_station",
]);

function sourceLabel(slot: MaterialSlotRead): string {
  if (slot.stale) return uiText("stale · treated as unknown");
  return uiText(
    slot.confidence === "operator_set"
      ? "Operator set"
      : slot.confidence === "externally_tracked"
        ? "Tracked spool"
        : "Provider state",
  );
}

function slotStateLabel(state: SlotState): string {
  return uiText(state === "loaded" ? "Loaded" : state === "empty" ? "Empty" : "Unknown");
}

export function PrinterMaterials({
  printer,
  actionsHost,
  inWorkspace = false,
  slotInUse,
}: {
  printer: PrinterRead;
  actionsHost?: HTMLDivElement | null;
  inWorkspace?: boolean;
  slotInUse?: string | null;
}) {
  return (
    <MaterialEditor
      key={printer.id}
      printer={printer}
      actionsHost={actionsHost}
      inWorkspace={inWorkspace}
      slotInUse={slotInUse}
    />
  );
}
function MaterialEditor({
  printer,
  actionsHost,
  inWorkspace = false,
  slotInUse,
}: {
  printer: PrinterRead;
  actionsHost?: HTMLDivElement | null;
  inWorkspace?: boolean;
  slotInUse?: string | null;
}) {
  useUiLocale();
  const nozzleId = useId();
  const owner = usePrinterMaterials(printer.id);
  const [review, setReview] = useState<
    | { phase: "idle" | "required" | "loading" }
    | { phase: "ready"; snapshot: PrinterMaterialStateRead }
  >({ phase: "idle" });
  const [state, setState] = useState<PrinterMaterialStateRead | null>(null);
  const [nozzle, setNozzle] = useState("");
  const [adoptedNozzle, setAdoptedNozzle] = useState<number | null>(null);
  const [removedSlotKeys, setRemovedSlotKeys] = useState<string[]>([]);
  const [slots, setSlots] = useState<DraftSlot[]>([]);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<DraftSlot | null>(null);
  const [loadedTarget, setLoadedTarget] = useState<DraftSlot | null>(null);
  const [pendingSpool, setPendingSpool] = useState<PendingSpool | null>(null);
  const [editedFields, setEditedFields] = useState<ReadonlySet<MaterialField>>(new Set());
  const [rejectedTarget, setRejectedTarget] = useState<string>();
  const [catalogDenied, setCatalogDenied] = useState(false);

  const canReadSpools = useAuth().user?.is_superuser === true;
  const spoolmanStatus = useSpoolmanStatus({ enabled: canReadSpools });
  const statusDenied = [401, 403].includes(parseApiError(spoolmanStatus.error).status);
  const spoolmanEnabled =
    canReadSpools && !statusDenied && !catalogDenied && spoolmanStatus.data?.enabled === true;
  const spoolsQuery = useSpools({ enabled: spoolmanEnabled });
  const spoolsUnavailable = spoolsQuery.isError;
  const spools =
    spoolmanEnabled && !spoolmanStatus.isError && !spoolsUnavailable
      ? (spoolsQuery.data ?? [])
      : [];
  const pickedCurrentSpool =
    pendingSpool && pendingSpool.choice.spool_selection_target !== rejectedTarget
      ? currentSpool(pendingSpool.choice, spools)
      : undefined;
  const activePick = pickedCurrentSpool ? pendingSpool : null;
  const pickNeedsReview = pendingSpool !== null && activePick === null;
  const replacesRecordedSpool = Boolean(editing && editing.spool_id !== null && activePick);
  const draft = editing && {
    ...editing,
    material_type:
      editing.material_type ||
      (!editedFields.has("material_type") ? activePick?.material.material_type || "" : ""),
    material_brand:
      !editedFields.has("material_brand") && (replacesRecordedSpool || !editing.material_brand)
        ? (activePick?.material.material_brand ?? editing.material_brand)
        : editing.material_brand,
    color_hex:
      !editedFields.has("color_hex") && (replacesRecordedSpool || editing.color_hex === null)
        ? activePick
          ? activePick.material.color_hex
          : editing.color_hex
        : editing.color_hex,
  };
  const materialTooLong = Boolean(draft && Array.from(draft.material_type.trim()).length > 64);
  const brandTooLong = Boolean(draft && Array.from(draft.material_brand.trim()).length > 128);
  const confirmTrackedMaterial = Boolean(
    activePick &&
    editing?.state === "loaded" &&
    editing.material_type.trim() &&
    !editedFields.has("material_type") &&
    editing.material_type.trim().toLowerCase() !== activePick.material.material_type.toLowerCase(),
  );
  const canSaveDraft =
    draft?.label.trim() &&
    !pickNeedsReview &&
    (draft.state !== "loaded" ||
      (draft.material_type.trim() && !materialTooLong && !brandTooLong && !confirmTrackedMaterial));

  function adopt(next: PrinterMaterialStateRead) {
    setState(next);
    const tool0 = next.tools.find((tool) => tool.tool_key === "tool0");
    const diameter = tool0?.nozzle_diameter_mm ?? null;
    setNozzle(diameter?.toString() ?? "");
    setAdoptedNozzle(diameter);
    setRemovedSlotKeys([]);
    setSlots(next.slots.filter((slot) => slot.source === "manual").map(fromSlot));
  }

  if (!state && owner.query.data) adopt(owner.query.data);
  async function reviewCurrent() {
    setReview({ phase: "loading" });
    const result = await owner.query.refetch();
    if (!owner.current()) return;
    setReview(
      result.isError || !result.data
        ? { phase: "required" }
        : { phase: "ready", snapshot: result.data },
    );
  }
  const readFailed = owner.query.isError;
  const disabled = busy || readFailed || review.phase !== "idle" || !printer.access.can_print;
  function addManualFeed() {
    let suffix = 0;
    const occupiedKeys = new Set([
      ...removedSlotKeys,
      ...slots.map((slot) => slot.slot_key),
      ...((owner.query.data ?? state)?.slots.map((slot) => slot.slot_key) ?? []),
    ]);
    while (occupiedKeys.has(`manual${suffix}`)) suffix += 1;
    beginEdit({
      slot_key: `manual${suffix}`,
      tool_key: "tool0",
      label: uiText("Manual feed {value1}", { value1: String(suffix + 1) }),
      state: "unknown",
      material_type: "",
      material_brand: "",
      color_hex: null,
      ...noSpool,
    });
  }

  function beginEdit(slot: DraftSlot) {
    setPendingSpool(null);
    setEditedFields(new Set());
    setEditing(slot);
  }

  function changeMaterial(field: MaterialField, value: string) {
    setEditedFields((previous) => new Set([...previous, field]));
    setEditing((previous) => previous && { ...previous, [field]: value });
  }

  function pickTrackedSpool(id: number | null) {
    if (id === null) {
      setPendingSpool(null);
      setEditing((previous) => previous && { ...previous, ...noSpool });
      return;
    }
    const spool = spools.find((row) => row.id === id);
    const target = spool?.selection_target;
    if (!spool || !target || target === rejectedTarget) return;
    setPendingSpool({
      choice: { ...chooseSpool(spool), spool_selection_target: target },
      material: {
        material_type: safeCatalogText(spool.material, 64),
        material_brand: safeCatalogText(spool.vendor_name, 128),
        color_hex: spoolDisplayColor(spool.color_hex)?.hex ?? null,
      },
    });
  }

  async function save(
    change: { kind: "state" } | { kind: "feed"; slot: DraftSlot; target?: string },
  ) {
    if (!state || disabled) return false;
    const target = change.kind === "feed" ? change.target : undefined;
    const diameter = nozzle ? Number(nozzle) : null;
    const tool =
      change.kind === "state" && diameter !== adoptedNozzle
        ? {
            tool_key: "tool0" as const,
            nozzle_diameter_mm: diameter,
          }
        : undefined;
    setBusy(true);
    try {
      let writtenSlot;
      if (change.kind === "feed") {
        const { slot } = change;
        const previousFeed = slots.find((row) => row.slot_key === slot.slot_key);
        const clearMaterial = slot.state !== "loaded" && slot.state !== previousFeed?.state;
        writtenSlot = {
          ...slot,
          label: slot.label === previousFeed?.label ? slot.label : slot.label.trim(),
          material_type: clearMaterial ? null : slot.material_type.trim() || null,
          material_brand: clearMaterial ? null : slot.material_brand.trim() || null,
          color_hex: clearMaterial ? null : slot.color_hex,
          ...(target && { spool_selection_target: target }),
        };
      }
      const result = await owner.save({
        mode: "merge",
        expected_updated_at: state.updated_at,
        tools: tool ? [tool] : [],
        slots: writtenSlot ? [writtenSlot] : [],
        removed_slot_keys: removedSlotKeys,
      });
      if (!owner.current()) return false;
      setState(result);
      if (writtenSlot) {
        // A provider observation can mask a manual feed in the receipt.
        const accepted = fromSlot(writtenSlot);
        setSlots((current) =>
          current.some((slot) => slot.slot_key === accepted.slot_key)
            ? current.map((slot) => (slot.slot_key === accepted.slot_key ? accepted : slot))
            : [...current, accepted],
        );
      }
      setRemovedSlotKeys([]);
      if (tool) {
        setAdoptedNozzle(tool.nozzle_diameter_mm);
      }
      toast.success(uiText("Materials and tools saved"));
      return true;
    } catch (error) {
      if (!owner.current()) return false;
      const status = parseApiError(error).status;
      if (target && (isSpoolSelectionTargetChanged(error) || status === 401 || status === 403)) {
        setRejectedTarget(target);
        if (status === 401 || status === 403) setCatalogDenied(true);
        else void spoolsQuery.refetch();
        return false;
      }
      if ([0, 409, 412, 428].includes(status) || status >= 500) setReview({ phase: "required" });
      if (status !== 409) toast.error(error);
      return false;
    } finally {
      setBusy(false);
    }
  }

  const denied =
    owner.retired ||
    (readFailed && [401, 403, 404].includes(parseApiError(owner.query.error).status));
  if (denied || (!state && readFailed))
    return (
      <div role="alert" className="space-y-3">
        <p>{uiText("materials.loadFailed")}</p>
        <Button variant="outline" onClick={() => void owner.query.refetch()}>
          {uiText("Retry")}
        </Button>
      </div>
    );
  if (!state)
    return (
      <div className="space-y-3">
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-40 w-full" />
      </div>
    );

  // A background read can contain newer facts than the manual draft. Keep its
  // dates tied to the same adopted version, even if a provider uses the same key.
  const manualObservations = new Map(
    state.slots
      .filter((slot) => slot.source === "manual")
      .map((slot) => [slot.slot_key, slot.observed_at]),
  );
  const providerSlots = (owner.query.data ?? state).slots.filter(
    (slot) =>
      slot.source !== "manual" &&
      (slot.source !== "moonraker_spoolman" || slot.external_spool_id != null),
  );
  const reviewedDiameter =
    review.phase === "ready"
      ? (review.snapshot.tools.find((tool) => tool.tool_key === "tool0")?.nozzle_diameter_mm ??
        null)
      : null;
  const reviewContent = (review.phase !== "idle" || readFailed) && (
    <section role="alert" className="space-y-3 rounded border border-border p-4">
      <p>{uiText("library.editConflict")}</p>
      <Button
        variant="outline"
        disabled={busy || review.phase === "loading"}
        onClick={() => void reviewCurrent()}
      >
        {uiText("Review current values")}
      </Button>
      {review.phase === "ready" && (
        <>
          <p>
            {uiText("library.latestVersion")}:{" "}
            {reviewedDiameter === null
              ? uiText("Unknown")
              : uiText("{value1} mm", { value1: reviewedDiameter })}
          </p>
          <ul>
            {review.snapshot.slots
              .filter((slot) => slot.source === "manual")
              .map((slot) => (
                <li key={slot.slot_key}>
                  {slot.label}: {slot.material_type ?? uiText("Unknown")}
                  {slot.spool_id !== null &&
                    ` · ${spoolIdentityLabel(slot.spool_id, slot.spool_name)}`}
                </li>
              ))}
          </ul>
          <Button
            disabled={busy}
            onClick={() => {
              adopt(review.snapshot);
              setReview({ phase: "idle" });
              setEditing(null);
              setLoadedTarget(null);
            }}
          >
            {uiText("Use current values")}
          </Button>
        </>
      )}
    </section>
  );
  const actions = (
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" size="sm" disabled={disabled} onClick={addManualFeed}>
        {uiText("Add feed")}
      </Button>
      <Button
        size="sm"
        onClick={() => void save({ kind: "state" })}
        loading={busy}
        disabled={disabled}
      >
        {uiText("Save state")}
      </Button>
    </div>
  );
  function markLoaded(slot: DraftSlot) {
    const draft: DraftSlot = { ...slot, state: "loaded" };
    if (draft.material_type.trim()) setLoadedTarget(draft);
    else beginEdit(draft);
  }
  function persistSlot(slot: DraftSlot, target?: string) {
    void save({ kind: "feed", slot, target }).then((saved) => {
      if (saved) {
        setEditing(null);
        setLoadedTarget(null);
      }
    });
  }

  function saveEditedSlot() {
    if (!draft || !canSaveDraft) return;
    const choice = activePick?.choice;
    const slot = choice
      ? {
          ...draft,
          spool_id: choice.spool_id,
          spool_name: choice.spool_name,
          spool_filament_id: choice.spool_filament_id,
        }
      : draft;
    persistSlot(slot, choice?.spool_selection_target);
  }
  return (
    <div className="printer-reference-surface printer-materials-reference">
      {actionsHost
        ? createPortal(actions, actionsHost)
        : !inWorkspace && <div className="flex justify-end">{actions}</div>}
      {!editing && !loadedTarget && reviewContent}
      <div className="printer-materials-nozzle">
        <label htmlFor={nozzleId} className="space-y-2 text-field font-medium text-foreground">
          {uiText("Tool 0 nozzle diameter (mm)")}
          {state.tools.some((tool) => tool.tool_key === "tool0" && tool.source !== "manual") && (
            <span className="block text-xs font-normal leading-relaxed text-muted-foreground">
              {uiText(
                "Provider-reported nozzle is shown while fresh; saving creates the manual fallback.",
              )}
            </span>
          )}
        </label>
        <Input
          id={nozzleId}
          className="text-field"
          type="number"
          min="0.1"
          max="5"
          step="0.01"
          value={nozzle}
          onChange={(event) => setNozzle(event.target.value)}
          disabled={disabled}
          placeholder={uiText("Unknown")}
        />
      </div>
      {inWorkspace &&
        (owner.query.data ?? state).tools.some((tool) => tool.tool_key !== "tool0") && (
          <dl className="printer-machine-facts">
            {(owner.query.data ?? state).tools
              .filter((tool) => tool.tool_key !== "tool0")
              .map((tool) => (
                <div key={`${tool.tool_key}:${tool.label}`}>
                  <dt>{tool.label}</dt>
                  <dd>
                    {!tool.stale && tool.nozzle_diameter_mm !== null
                      ? uiText("{value1} mm", { value1: tool.nozzle_diameter_mm })
                      : uiText("Unknown")}
                  </dd>
                </div>
              ))}
          </dl>
        )}
      {inWorkspace && providerSlots.some((slot) => BANKED_SOURCES.has(slot.source)) && (
        <MachineMaterials
          setup={{
            slots: providerSlots.filter((slot) => BANKED_SOURCES.has(slot.source)),
            nozzle: undefined,
            isPending: false,
            isError: false,
          }}
          reportsMaterials
          heading={uiText("Provider state")}
          slotInUse={slotInUse}
        />
      )}
      <div className="printer-reference-list">
        {providerSlots
          .filter((slot) => !inWorkspace || !BANKED_SOURCES.has(slot.source))
          .map((slot) => (
            <div key={`${slot.source}-${slot.slot_key}`} className="printer-reference-row">
              <div>
                {slot.source === "moonraker_spoolman" ? (
                  <MoonrakerSpoolReference slot={slot} />
                ) : (
                  <>
                    <h3>{slot.label}</h3>
                    <p>
                      {sourceLabel(slot)} ·{" "}
                      {slot.state === "loaded"
                        ? [slot.material_brand, slot.material_type].filter(Boolean).join(" · ") ||
                          uiText("Unknown")
                        : slotStateLabel(slot.state)}
                      {slot.state === "loaded" ? ` · ${slotStateLabel(slot.state)}` : ""}
                      {stationSpoolReference(slot) && ` · ${stationSpoolReference(slot)}`}
                      {slot.observed_at && (
                        <>
                          {" · "}
                          <SlotObservationTime value={slot.observed_at} />
                        </>
                      )}
                    </p>
                  </>
                )}
              </div>
            </div>
          ))}
        {slots.map((slot, index) => (
          <div key={`${slot.slot_key}:${index}`} className="printer-reference-row">
            <div>
              <h3 className="flex items-center gap-2">
                {inWorkspace &&
                  slot.state === "loaded" &&
                  slot.color_hex &&
                  /^#[\da-f]{6}$/i.test(slot.color_hex) && (
                    <span
                      aria-hidden="true"
                      className="size-3 rounded-md border border-border"
                      style={{ backgroundColor: slot.color_hex }}
                    />
                  )}
                {slot.label}
              </h3>
              <p>
                {uiText("Manual feed")} · {slotStateLabel(slot.state)}
                {slot.material_type ? ` · ${slot.material_type}` : ""}
                {slot.material_brand ? ` · ${slot.material_brand}` : ""}
                {slot.spool_id !== null &&
                  ` · ${spoolIdentityLabel(slot.spool_id, slot.spool_name)}`}
                {" · "}
                <SlotObservationTime value={manualObservations.get(slot.slot_key)} />
              </p>
            </div>
            <div className="printer-reference-actions">
              <Button
                size="xs"
                variant="outline"
                disabled={disabled}
                onClick={() => beginEdit({ ...slot })}
              >
                {uiText("Edit")}
              </Button>
              {slot.state !== "loaded" && (
                <Button
                  size="xs"
                  variant="outline"
                  disabled={disabled}
                  onClick={() => markLoaded(slot)}
                >
                  {uiText("Set as loaded")}
                </Button>
              )}
              <Button
                size="xs"
                variant="danger"
                disabled={disabled}
                onClick={() => {
                  setRemovedSlotKeys((current) => [...current, slot.slot_key]);
                  setSlots((current) => current.filter((row) => row.slot_key !== slot.slot_key));
                }}
              >
                {uiText("Remove")}
              </Button>
            </div>
          </div>
        ))}
        {slots.length === 0 && providerSlots.length === 0 && (
          <p className="py-5 text-sm text-muted-foreground">
            {uiText("No manual feeds. Add one for an external or unsupported filament path.")}
          </p>
        )}
      </div>
      <p className="text-xs leading-relaxed text-muted-foreground">
        {uiText(
          "Selecting a tracked spool does not mark it loaded; use “Set as loaded” explicitly.",
        )}
      </p>
      {inWorkspace && <div className="flex justify-end border-t border-border pt-3">{actions}</div>}
      <Modal
        open={editing !== null}
        onClose={() => {
          if (!busy) setEditing(null);
        }}
        title={uiText(
          editing && slots.some((slot) => slot.slot_key === editing.slot_key)
            ? "Edit manual feed"
            : "Add manual feed",
        )}
        description={uiText("Set the feed state and material, then save.")}
        footer={
          <>
            <Button variant="outline" disabled={busy} onClick={() => setEditing(null)}>
              {uiText("Cancel")}
            </Button>
            <Button loading={busy} disabled={disabled || !canSaveDraft} onClick={saveEditedSlot}>
              {uiText("Save state")}
            </Button>
          </>
        }
      >
        {editing && draft && (
          <div className="space-y-5">
            {reviewContent}
            <fieldset className="space-y-4 border-t border-border pt-4">
              <legend className="pr-3 text-sm font-semibold">{uiText("Feed state")}</legend>
              <label className="block space-y-2 text-field font-medium">
                {uiText("Feed label")}
                <Input
                  value={editing.label}
                  disabled={disabled}
                  onChange={(event) => setEditing({ ...editing, label: event.target.value })}
                />
              </label>
              <label className="block space-y-2 text-field font-medium">
                {uiText("State")}
                <select
                  className={selectClassName}
                  value={editing.state}
                  disabled={disabled}
                  onChange={(event) =>
                    setEditing({ ...editing, state: parseSlotState(event.target.value) })
                  }
                >
                  <option value="unknown">{uiText("Unknown")}</option>
                  <option value="empty">{uiText("Empty")}</option>
                  <option value="loaded">{uiText("Loaded")}</option>
                </select>
              </label>
            </fieldset>
            <fieldset className="space-y-4 border-t border-border pt-4">
              <legend className="pr-3 text-sm font-semibold">{uiText("Material")}</legend>
              <div className="grid gap-4 sm:grid-cols-2">
                <label className="block space-y-2 text-field font-medium">
                  {uiText("Material type")}
                  {draft.state === "loaded" && !draft.material_type.trim() && (
                    <span aria-hidden className="ms-2 text-xs font-normal text-muted-foreground">
                      {uiText("Required")}
                    </span>
                  )}
                  <Input
                    value={draft.material_type}
                    disabled={disabled || editing.state !== "loaded"}
                    required={editing.state === "loaded"}
                    aria-invalid={materialTooLong || undefined}
                    onChange={(event) => changeMaterial("material_type", event.target.value)}
                  />
                  {materialTooLong && (
                    <span aria-hidden className="text-xs text-warning">
                      {uiText("collection.nameTooLong", { limit: 64 })}
                    </span>
                  )}
                </label>
                <label className="block space-y-2 text-field font-medium">
                  {uiText("Brand")}
                  <Input
                    value={draft.material_brand}
                    disabled={disabled || editing.state !== "loaded"}
                    aria-invalid={brandTooLong || undefined}
                    onChange={(event) => changeMaterial("material_brand", event.target.value)}
                  />
                  {brandTooLong && (
                    <span aria-hidden className="text-xs text-warning">
                      {uiText("collection.nameTooLong", { limit: 128 })}
                    </span>
                  )}
                </label>
                <label className="block space-y-2 text-field font-medium">
                  {uiText("Color")}
                  <div className="flex h-10 items-center gap-3 rounded-md border border-input bg-field-surface px-3">
                    <input
                      type="color"
                      aria-label={uiText("Color")}
                      value={draft.color_hex ?? DEFAULT_FILAMENT_HEX}
                      disabled={disabled || editing.state !== "loaded"}
                      onChange={(event) =>
                        changeMaterial("color_hex", event.target.value.toUpperCase())
                      }
                    />
                    <span className="font-mono text-xs">
                      {draft.color_hex ?? <MissingReading>{uiText("Unknown")}</MissingReading>}
                    </span>
                  </div>
                </label>
                {spoolmanEnabled && (
                  <div className="min-w-0 space-y-2 sm:col-span-2">
                    <SpoolPicker
                      label={uiText("Tracked spool")}
                      inventory={spools}
                      value={pickedCurrentSpool?.id ?? null}
                      selectionChanged={pickNeedsReview}
                      disabled={disabled}
                      clearLabel={uiText("No tracked spool")}
                      canSelect={(spool) =>
                        Boolean(spool.selection_target && spool.selection_target !== rejectedTarget)
                      }
                      recorded={
                        editing.spool_id !== null
                          ? {
                              label: uiText("materials.recordedSpool", {
                                spool: spoolIdentityLabel(editing.spool_id, editing.spool_name),
                              }),
                              selected: pendingSpool === null,
                              onSelect: () => setPendingSpool(null),
                            }
                          : undefined
                      }
                      onChange={pickTrackedSpool}
                    />
                    {spoolsUnavailable && (
                      <ErrorState
                        message={spoolmanErrorMessage(spoolsQuery.error)}
                        retryLabel={uiText("Retry")}
                        onRetry={() => void spoolsQuery.refetch()}
                        retrying={spoolsQuery.isFetching}
                      />
                    )}
                  </div>
                )}
                {pickNeedsReview && (
                  <div className="space-y-2">
                    <p role="status" className="text-xs text-muted-foreground">
                      {uiText("spoolman.selection.required")}
                    </p>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={disabled}
                      onClick={() => pickTrackedSpool(null)}
                    >
                      {uiText("spoolman.selection.clear")}
                    </Button>
                  </div>
                )}
                {confirmTrackedMaterial && (
                  <p role="status" className="text-xs text-muted-foreground">
                    {uiText("materials.confirmTrackedMaterial")}
                  </p>
                )}
              </div>
            </fieldset>
          </div>
        )}
      </Modal>
      <ConfirmModal
        open={loadedTarget !== null}
        onClose={() => setLoadedTarget(null)}
        onConfirm={() => {
          if (loadedTarget) persistSlot(loadedTarget);
        }}
        variant="default"
        busy={busy}
        confirmDisabled={disabled}
        title={uiText("Set {value1} as loaded?", { value1: loadedTarget?.label ?? "" })}
        description={uiText(
          "This updates manually recorded material state. It does not change material physically loaded in the printer.",
        )}
        confirmLabel={uiText("Confirm loaded feed")}
      >
        {reviewContent}
        <dl className="printer-reference-facts">
          <div>
            <dt>{uiText("Printer")}</dt>
            <dd>{printer.name}</dd>
          </div>
          <div>
            <dt>{uiText("Feed label")}</dt>
            <dd>{loadedTarget?.label}</dd>
          </div>
          <div>
            <dt>{uiText("Material")}</dt>
            <dd>{loadedTarget?.material_type || uiText("Unknown")}</dd>
          </div>
        </dl>
      </ConfirmModal>
    </div>
  );
}

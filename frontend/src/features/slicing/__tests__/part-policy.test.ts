/** Part tools remain gated by the selected engine, printer and support settings on every plate. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { boxSoup } from "@/test-support/meshes";
import { aSlice, sliceDefaults, sliceProfile } from "@/test-support/slicing";
import type { ObjectOptions, SliceCapability, SliceModifier, SliceProfile } from "@/types/slicing";
import { atPose, origin } from "../placement";
import { createBook } from "../plate-book";
import {
  currentSlots,
  partIssue,
  paletteProfiles,
  modifierFits,
  availableFeatures,
} from "../part-policy";

const profile = { ...sliceProfile, multicolor: true };
const features: SliceCapability[] = [
  "multicolor",
  "modifiers",
  "support_paint",
  "object_settings",
  "color_paint",
];
const source = { name: "Sheet", positions: boxSoup([-5, -5, 0], [5, 5, 10]), file: null };
const box: SliceModifier = {
  kind: "support_enforcer",
  width: 4,
  depth: 4,
  height: 6,
  x: 0,
  y: 0,
  z: 3,
};

function project(options: ObjectOptions, supports = false) {
  return createBook(
    [
      { number: 1, items: [atPose(source, origin)] },
      {
        number: 2,
        items: [atPose(source, origin), atPose(source, { ...origin, x: 15, ...options })],
      },
    ],
    { ...sliceDefaults, enable_support: supports },
    null,
  );
}
describe("Part compatibility", () => {
  it("keeps only compatible profile choices", () => {
    const choices = paletteProfiles(profile, [
      profile,
      { ...profile, id: "nozzle", nozzle_mm: 0.6 },
      { ...profile, id: "other", process: "Draft" },
      { ...profile, id: "petg", material: "PETG" },
      { ...profile, id: "small", machine: "Mini" },
      { ...profile, id: "no", multicolor: false },
    ]);
    expect(choices.map((p) => p.id)).toEqual([profile.id]);
    const old = { profile_id: profile.id, profile_sha256: "a".repeat(64), color: "#000000" };
    const book = {
      ...project({ filament: 2 }),
      filaments: [{ ...old, profile_sha256: profile.sha256 }, old],
    };
    expect(partIssue(book, features, profile, choices)?.kind).toBe("paletteStale");
  });
  it("blocks unsupported object tools on replay", () => {
    const plain = availableFeatures(features, { ...profile, multicolor: false });
    expect(plain).not.toContain("multicolor");
    expect(plain).not.toContain("color_paint");
    expect(availableFeatures(features, sliceProfile)).toEqual(plain);
    for (const options of [
      { overrides: { wall_loops: 4 } },
      { modifiers: [box] },
      { filament: 2 },
    ]) {
      expect(partIssue(project(options, true), [], profile, [profile])).toMatchObject({
        kind: "toolUnavailable",
        plate: 2,
        object: 2,
      });
    }
  });
  it("requires supports before using enforcement", () => {
    const actions: ObjectOptions[] = [
      { supports: [{ first: 2, last: 3, mode: "block" }] },
      { modifiers: [box] },
      { modifiers: [{ ...box, kind: "support_blocker" }] },
    ];
    for (const options of actions) {
      expect(partIssue(project(options), features, profile, [profile])).toMatchObject({
        kind: "supportNeeded",
        plate: 2,
        object: 2,
      });
      expect(partIssue(project(options, true), features, profile, [profile])).toBeNull();
    }
  });
  it("keeps modifiers out of excluded plate zones", () => {
    const item = atPose(source, origin);
    const bed = { ...profile.bed, exclusions: [{ left: 5, right: 10, front: -4, back: 5 }] };
    expect(modifierFits(item, { ...box, x: 4 }, bed)).toBe(false);
    expect(modifierFits(item, { ...box, x: 3 }, bed)).toBe(true);
  });
  it("validates modifier bounds after a transform", () => {
    const item = atPose(source, { ...origin, x: 120 });
    expect(modifierFits(item, box, profile.bed)).toBe(true);
    expect(modifierFits(item, { ...box, x: -7 }, profile.bed)).toBe(false);
    expect(modifierFits(item, { ...box, x: 5 }, profile.bed)).toBe(true);
    expect(modifierFits(item, { ...box, x: 6.5 }, profile.bed)).toBe(false);
    expect(modifierFits(item, { ...box, z: 2 }, profile.bed)).toBe(false);
    expect(modifierFits(item, { ...box, z: 13 }, profile.bed)).toBe(false);
    expect(modifierFits(item, { ...box, width: 0 }, profile.bed)).toBe(false);
    expect(
      partIssue(project({ modifiers: [{ ...box, x: 14 }] }, true), features, profile, [profile])
        ?.kind,
    ).toBe("boxOutside");
  });

  it("filters secondary filaments by verified palette compatibility", () => {
    const active = { ...profile, palette_compatibility_sha256: "1".repeat(64) };
    const other = { ...active, id: "silk", filament: "PLA Silk" };
    const choices = paletteProfiles(active, [
      active,
      other,
      { ...active, id: "smooth", palette_compatibility_sha256: "2".repeat(64) },
      { ...other, id: "wrong-material", material: "PETG" },
      { ...profile, id: "unverified" },
    ]);
    expect(choices.map((item) => item.id)).toEqual([active.id, other.id]);
  });
  it("keeps legacy palette choices isolated from verified profiles", () => {
    const silk = { ...profile, id: "silk", filament: "PLA Silk" };
    const verified = { ...profile, id: "other", palette_compatibility_sha256: "3".repeat(64) };
    const choices = paletteProfiles(profile, [profile, silk, verified]);
    expect(choices.map((item) => item.id)).toEqual([profile.id, silk.id]);
  });
});

describe("Historical material assignments", () => {
  const active = { ...profile, palette_compatibility_sha256: "1".repeat(64) };
  const secondary = { ...active, id: "silk", sha256: "a".repeat(64), filament: "PLA Silk" };
  const slots = [
    { profile_id: profile.id, profile_sha256: profile.sha256, color: "#332211" },
    { profile_id: secondary.id, profile_sha256: secondary.sha256, color: "#CCAA88" },
  ];

  function reopen(catalog: SliceProfile[], saved: SliceProfile = profile) {
    const replay = aSlice();
    replay.plan.profile = { ...saved };
    const configuration = replay.plan.configuration;
    configuration.filaments = structuredClone(slots);
    configuration.objects[0].filament = 2;
    const book = createBook(
      [{ number: 1, items: [atPose(source, configuration.objects[0])] }],
      sliceDefaults,
      replay,
    );
    const choices = paletteProfiles(replay.plan.profile, catalog);
    const issue = partIssue(book, features, replay.plan.profile, choices);
    return { replay, choices, issue };
  }

  it("reopens an unchanged secondary material after palette metadata is added", () => {
    const { replay, choices, issue } = reopen([secondary, active]);
    expect(issue).toBeNull();
    expect(choices).toEqual([secondary, active]);
    expect(replay.plan.profile).not.toHaveProperty("palette_compatibility_sha256");
    expect(currentSlots(replay.plan.configuration.filaments ?? [], replay.plan.profile)).toEqual(
      slots,
    );
    expect(replay.plan.configuration.filaments).toEqual(slots);
    expect(replay.plan.configuration.objects[0].filament).toBe(2);
  });

  it.each([
    { ...active, id: "other" },
    { ...active, sha256: "e".repeat(64) },
  ])("refuses a replacement primary when restoring a palette", (replacement) => {
    const { choices, issue } = reopen([replacement, secondary], active);
    expect(choices).toEqual([]);
    expect(issue?.kind).toBe("paletteStale");
  });

  it.each([
    { ...secondary, id: "other" },
    { ...secondary, sha256: "b".repeat(64) },
  ])(
    "keeps a replaced secondary unavailable despite a matching palette fingerprint",
    (replacement) => {
      const { replay, issue } = reopen([active, replacement], active);
      expect(issue?.kind).toBe("paletteStale");
      expect(replay.plan.configuration.filaments).toEqual(slots);
    },
  );

  it("blocks a primary that no longer supports multicolor", () => {
    const { choices, issue } = reopen([{ ...profile, multicolor: false }, secondary], active);
    expect(choices).toEqual([]);
    expect(issue?.kind).toBe("paletteStale");
  });

  const previous = "2".repeat(64);
  it.each([
    { saved: profile, fingerprint: previous },
    { saved: profile, fingerprint: undefined },
    { saved: { ...profile, palette_compatibility_sha256: previous }, fingerprint: previous },
  ])(
    "checks live material compatibility against the current primary fingerprint",
    ({ saved, fingerprint }) => {
      const other = { ...secondary, palette_compatibility_sha256: fingerprint };
      const { choices, issue } = reopen([active, other], saved);
      expect(choices).toEqual([active]);
      expect(issue?.kind).toBe("paletteStale");
    },
  );
});

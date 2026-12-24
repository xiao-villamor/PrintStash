/** A refused archive must say why and leave the receiving installation as it was. */
import { gunzipSync } from "node:zlib";
import { ingestModelFixture } from "../util";
import {
  truncated,
  withAlteredMember,
  withInvalidBlock,
  withoutTrailer,
  withWrongChecksum,
  type Archive,
} from "./archive";
import { expect, TARGET_ADMIN, test, type Moved } from "./fixtures";
import { observeInstallation, uploadBackup } from "./library";
import type { Page } from "../helpers";

async function readNotices(page: Page) {
  const notices = page.locator("[data-sonner-toast]");
  await notices.first().waitFor();
  return notices.evaluateAll((elements) =>
    elements.map((element) => ({
      type: element.getAttribute("data-type"),
      text: element.textContent,
    })),
  );
}

const INVALID = /not a valid PrintStash backup/;

const DAMAGED: {
  name: string;
  damage: (moved: Moved) => Archive;
  decodes: RegExp | null;
  reason: RegExp;
}[] = [
  {
    name: "a wrong gzip checksum",
    damage: ({ archive }) => withWrongChecksum(archive),
    decodes: /incorrect data check/,
    reason: INVALID,
  },
  {
    name: "half of its bytes missing",
    damage: ({ archive }) => truncated(archive),
    decodes: /unexpected end of file/,
    reason: INVALID,
  },
  {
    name: "its gzip trailer missing",
    damage: ({ archive }) => withoutTrailer(archive),
    decodes: /unexpected end of file/,
    reason: INVALID,
  },
  {
    name: "an invalid deflate block",
    damage: ({ archive }) => withInvalidBlock(archive),
    decodes: /invalid block type/,
    reason: INVALID,
  },
  {
    name: "an altered Artifact",
    damage: ({ archive, library }) => withAlteredMember(archive, library.artifacts[0].bytes),
    decodes: null,
    reason: /not a valid PrintStash backup|damaged|corrupt|changed/i,
  },
];

test.describe("archives an installation refuses", () => {
  for (const { name, damage, decodes, reason } of DAMAGED) {
    test(`refuses an archive with ${name}`, async ({ moved, site }) => {
      const damaged = damage(moved);
      if (decodes) expect(() => gunzipSync(damaged.bytes)).toThrow(decodes);
      else expect(gunzipSync(damaged.bytes)).toHaveLength(gunzipSync(moved.archive.bytes).length);

      const target = await site.install("target", TARGET_ADMIN, { vault: moved.vault });
      const page = await site.signIn(target, TARGET_ADMIN);
      await ingestModelFixture(page, "kept-model", "gcode");
      const before = await observeInstallation(page, target);
      expect(before).toMatchObject({ listed: [], owned: [], adoptable: [], acceptedUploads: 0 });

      const refused = await uploadBackup(page, damaged);
      expect.soft(refused.status()).toBe(409);
      expect
        .soft(await readNotices(page))
        .toEqual([{ type: "error", text: expect.stringMatching(reason) }]);
      await page.reload();
      await expect.soft(page.getByText("No backups to restore", { exact: true })).toBeVisible();
      expect(await observeInstallation(page, target)).toEqual(before);

      const intact = await uploadBackup(page, moved.archive);
      expect(intact.status(), "the refused upload must not occupy its name").toBe(201);
    });
  }

  test("refuses an archive whose vault lived at another path", async ({ moved, site }) => {
    const target = await site.install("target", TARGET_ADMIN);
    expect(site.vault).not.toBe(moved.vault);
    const page = await site.signIn(target, TARGET_ADMIN);
    await ingestModelFixture(page, "kept-model", "gcode");
    const before = await observeInstallation(page, target);

    const refused = await uploadBackup(page, moved.archive);
    expect(refused.status()).toBe(409);
    expect.soft(await refused.json()).toMatchObject({
      detail: "backup_restore_key_outside_storage",
    });
    const notices = await readNotices(page);
    expect
      .soft(notices)
      .toEqual([{ type: "error", text: expect.stringMatching(/path|folder|location/i) }]);
    expect.soft(notices[0]?.text).not.toContain("backup_restore_key_outside_storage");
    await page.reload();
    expect(await observeInstallation(page, target)).toEqual(before);
  });
});

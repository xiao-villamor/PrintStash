/* The tags of a Model page are the saved ones. A change that was refused, lost or
 * overtaken is told as not saved, by name, until it is saved or given up. */
import { useQuery } from "@tanstack/react-query";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { getModel } from "@/lib/api/models";
import { queryKeys } from "@/lib/query-client";
import { aModel, aTag } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { ModelRead } from "@/types";
import { ModelTagsField } from "../model-tags-field";

type Fate = "saved" | "refused" | "forbidden" | "request lost" | "answer lost";

function Page() {
  const { data, refetch } = useQuery({
    queryKey: queryKeys.model(1),
    queryFn: () => getModel(1),
  });
  return (
    <>
      <button onClick={() => void refetch()}>Read again</button>
      {data && <Saved model={data} />}
    </>
  );
}

function Saved({ model }: { model: ModelRead }) {
  return (
    <section aria-label="Tags of the page">
      <ModelTagsField
        model={model}
        suggestions={[aTag({ id: 1, name: "petg" }), aTag({ id: 2, name: "spare" })]}
        canEdit
        onSaved={(tags, base) =>
          app.client.setQueryData(queryKeys.model(1), { ...model, tags, ...base })
        }
      />
    </section>
  );
}

let app: ReturnType<typeof renderApp>;

function open(tags: string[], ...fates: Fate[]) {
  const server = { stored: aModel({ tags }) };
  const write = (tagsNow: string[]) => {
    server.stored = {
      ...server.stored,
      tags: tagsNow,
      edit_version: server.stored.edit_version + 1,
    };
  };
  app = renderApp(<Page />, {
    seed: [[queryKeys.model(1), server.stored]],
    routes: {
      "GET /api/v1/models/1": () => json(server.stored),
      "POST /api/v1/models/batch/tags": (_url, init) => {
        const fate = fates.shift() ?? "saved";
        const { add, remove, expected_versions: expected } = JSON.parse(String(init?.body));
        if (fate === "request lost") throw new TypeError("Failed to fetch");
        if (fate === "refused") return json({ detail: "busy" }, 503);
        if (fate === "forbidden") return json({ detail: "tag_create_forbidden" }, 403);
        const { edit_epoch, edit_version } = server.stored;
        if (expected[1].edit_version !== edit_version)
          return json({
            succeeded_count: 0,
            succeeded_ids: [],
            succeeded_versions: {},
            failed_count: 1,
            failed: [{ model_id: 1, reason: "edit_conflict" }],
          });
        write([...server.stored.tags.filter((tag) => !remove.includes(tag)), ...add]);
        if (fate === "answer lost") throw new TypeError("Failed to fetch");
        return json({
          succeeded_count: 1,
          succeeded_ids: [1],
          succeeded_versions: { 1: { edit_epoch, edit_version: edit_version + 1 } },
          failed_count: 0,
          failed: [],
        });
      },
    },
  });
  return { server, write };
}

const editor = () => screen.findByRole("dialog", { name: "Edit Model tags" });
const page = () => within(screen.getByRole("region", { name: "Tags of the page" }));
const openEditor = () => userEvent.click(page().getByRole("button", { name: /^(Add|Edit) tags/ }));

async function add(tag: string) {
  await openEditor();
  await userEvent.click(within(await editor()).getByRole("option", { name: new RegExp(tag) }));
}

async function remove(tag: string) {
  await openEditor();
  await userEvent.click(within(await editor()).getByRole("button", { name: `Remove ${tag}` }));
}

async function close() {
  await userEvent.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Edit Model tags" })).toBeNull());
}

const failure = async () => within(await editor()).findByRole("alert");

describe("ModelTagsField", () => {
  it.each(["refused", "forbidden", "request lost"] as const)(
    "keeps an addition that was %s out of the saved tags",
    async (fate) => {
      open(["petg"], fate);
      await add("spare");
      await failure();
      await close();
      expect(page().getByText("petg")).toBeVisible();
      expect(page().queryByText("spare")).toBeNull();
    },
  );

  it.each(["refused", "forbidden", "request lost"] as const)(
    "keeps a tag whose removal was %s among the saved tags",
    async (fate) => {
      open(["petg"], fate);
      await remove("petg");
      await failure();
      await close();
      expect(page().getByText("petg")).toBeVisible();
    },
  );

  it("names the unsaved changes on the page", async () => {
    open(["petg"], "refused", "refused");
    await add("spare");
    await failure();
    await userEvent.click(within(await editor()).getByRole("button", { name: "Remove petg" }));
    await failure();
    await close();
    const alert = page().getByRole("alert");
    expect(alert).toHaveTextContent("The save was not confirmed.");
    expect(alert).toHaveTextContent("Add tags: spare");
    expect(alert).toHaveTextContent("Remove tags: petg");
  });

  it("saves the change when the page is asked to try again", async () => {
    const { server } = open(["petg"], "refused");
    await add("spare");
    await failure();
    await close();
    await userEvent.click(page().getByRole("button", { name: "Retry" }));
    expect(await page().findByText("spare")).toBeVisible();
    expect(page().queryByRole("alert")).toBeNull();
    expect(server.stored.tags).toEqual(["petg", "spare"]);
  });

  it("forgets the change when the saved tags are chosen", async () => {
    const { server } = open(["petg"], "refused");
    await add("spare");
    await failure();
    await close();
    await userEvent.click(page().getByRole("button", { name: "Use saved tags" }));
    await waitFor(() => expect(page().queryByRole("alert")).toBeNull());
    expect(page().queryByText("spare")).toBeNull();
    expect(server.stored.tags).toEqual(["petg"]);
  });

  it("stops warning once a tag whose answer was lost is read as saved", async () => {
    open([], "answer lost");
    await add("petg");
    await waitFor(() => expect(page().getByText("petg")).toBeVisible());
    await close();
    expect(page().queryByRole("alert")).toBeNull();
  });

  it("saves the next tag after the answer to the last one was lost", async () => {
    const { server } = open([], "answer lost");
    await add("petg");
    await waitFor(() => expect(page().getByText("petg")).toBeVisible());
    await close();
    await add("spare");
    await waitFor(() => expect(server.stored.tags).toEqual(["petg", "spare"]));
    await close();
    expect(await page().findByText("spare")).toBeVisible();
  });

  it("tries an unsaved change again together with the next one", async () => {
    const { server } = open([], "request lost");
    await add("petg");
    await failure();
    await close();
    await add("spare");
    await waitFor(() => expect(server.stored.tags).toEqual(["petg", "spare"]));
    expect(await within(await editor()).findByText("Saved")).toBeVisible();
  });

  it("drops the warning when the refused change is taken back", async () => {
    open(["petg"], "forbidden");
    await add("spare");
    await failure();
    await userEvent.click(within(await editor()).getByRole("button", { name: "Remove spare" }));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("keeps an unsaved change over tags that somebody else saved meanwhile", async () => {
    const { server, write } = open(["petg"], "refused");
    await add("spare");
    await failure();
    await close();
    write(["petg", "urgent"]);
    await userEvent.click(screen.getByRole("button", { name: "Read again" }));
    expect(await page().findByText("urgent")).toBeVisible();
    expect(page().getByRole("alert")).toHaveTextContent("Add tags: spare");
    await userEvent.click(page().getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(server.stored.tags).toEqual(["petg", "urgent", "spare"]));
  });

  it("waits for a review before saving over somebody else's change", async () => {
    const { server, write } = open(["petg"]);
    write(["petg", "urgent"]);
    await add("spare");
    expect(await failure()).toHaveTextContent("This item changed elsewhere.");
    await userEvent.click(within(await editor()).getByRole("button", { name: "Remove petg" }));
    await close();
    expect(server.stored.tags).toEqual(["petg", "urgent"]);
    expect(page().getByRole("alert")).toHaveTextContent("Remove tags: petg");
    await userEvent.click(page().getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(server.stored.tags).toEqual(["urgent", "spare"]));
  });
});

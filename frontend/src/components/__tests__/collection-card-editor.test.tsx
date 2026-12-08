/** Collection edits finish only after the server saves the chosen name or cover. */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CollectionCardRename, CollectionCoverEditor } from "@/components/collection-card-editor";
import { aCollection, aModel } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";

const collection = aCollection();
const coverRoute = "/api/v1/collections/1/cover";
const automatic = { kind: "automatic" } as const;

describe("collection card editor", () => {
  afterEach(() => vi.restoreAllMocks());

  it("discards a rename draft on Escape", async () => {
    const user = userEvent.setup();
    const onEnd = vi.fn<(saved: boolean) => void>();
    const app = renderApp(<CollectionCardRename collection={collection} onEnd={onEnd} />);

    const name = screen.getByRole("textbox", { name: "Collection name" });
    expect(name).toHaveFocus();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await user.clear(name);
    await user.type(name, "New parts{Escape}");

    expect(onEnd).toHaveBeenCalledWith(false);
    expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
  });

  it("saves the trimmed rename from the draft retained after a rejection", async () => {
    const user = userEvent.setup();
    const onEnd = vi.fn<(saved: boolean) => void>();
    const update = vi
      .fn<() => Response>()
      .mockImplementationOnce(() => json({ detail: "Name already exists" }, 409))
      .mockImplementationOnce(() => json(aCollection({ name: "New parts" })));
    const app = renderApp(<CollectionCardRename collection={collection} onEnd={onEnd} />, {
      routes: { "PATCH /api/v1/collections/1": update },
    });

    const name = screen.getByRole("textbox", { name: "Collection name" });
    const save = screen.getByRole("button", { name: "Save" });
    await user.clear(name);
    await user.type(name, " New parts ");
    await user.click(save);
    await waitFor(() => expect(save).toBeEnabled());
    expect(name).toHaveValue(" New parts ");
    expect(onEnd).not.toHaveBeenCalled();

    await user.click(save);
    await waitFor(() => expect(onEnd).toHaveBeenCalledWith(true));
    expect(app.requestsWithMethod("PATCH").map(({ body }) => JSON.parse(body))).toEqual([
      { name: "New parts" },
      { name: "New parts" },
    ]);
  });

  it("saves a curated cover of at most four models", async () => {
    const user = userEvent.setup();
    const onSaved = vi.fn<() => void>();
    const ids = [11, 12, 13, 14, 15];
    const selected = { kind: "models", model_ids: ids.slice(1) };
    const app = renderApp(
      <CollectionCoverEditor collection={collection} onClose={() => {}} onSaved={onSaved} />,
      {
        routes: {
          [`GET ${coverRoute}`]: json(automatic),
          [`PUT ${coverRoute}`]: json(selected),
          "GET /api/v1/models/browse": json({
            items: ids.map((id) => ({ kind: "model", model: aModel({ id, name: `Part ${id}` }) })),
            total: ids.length,
            next_cursor: null,
            browse_revision: "r1",
            authorization_revision: "a1",
            geometry_revision: null,
          }),
        },
      },
    );

    const save = await screen.findByRole("button", { name: "Save cover" });
    expect(save).toBeDisabled();
    await user.click(screen.getByRole("tab", { name: "Choose models" }));
    const choices = await screen.findAllByRole("checkbox", { name: /^Part / });
    for (const choice of choices.slice(0, 4)) await user.click(choice);
    expect(choices[4]).toBeDisabled();
    await user.click(choices[0]);
    await user.click(choices[4]);
    await user.click(save);

    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
    expect(app.requestsWithMethod("PUT").map(({ body }) => JSON.parse(body))).toEqual([selected]);
  });

  it("requires a decodable image before enabling Save", async () => {
    const user = userEvent.setup();
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:collection-cover");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    renderApp(
      <CollectionCoverEditor collection={collection} onClose={() => {}} onSaved={() => {}} />,
      { routes: { [`GET ${coverRoute}`]: json(automatic) } },
    );

    await user.click(await screen.findByRole("tab", { name: "Upload image" }));
    const input = screen.getByLabelText("Cover image");
    const save = screen.getByRole("button", { name: "Save cover" });
    const cover = new File(["cover"], "cover.png", { type: "image/png" });
    await user.upload(input, cover);
    expect(save).toBeDisabled();
    fireEvent.error(screen.getByRole("img"));
    expect(screen.getByRole("alert")).toBeVisible();
    expect(save).toBeDisabled();

    await user.upload(input, cover);
    fireEvent.load(screen.getByRole("img"));
    expect(save).toBeEnabled();
  });
});

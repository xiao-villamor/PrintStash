/** The print dialog's code arrives on demand: the wait, a failed download, what a close keeps. */
import "@testing-library/jest-dom/vitest";
import { useState, type ComponentProps } from "react";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DeferredSendDialog } from "@/components/model-detail/deferred-send-dialog";
import { RevisionDeliveryActions } from "@/components/model-detail/revision-delivery-actions";
import { sendDialog } from "@/components/model-detail/send-dialog-loader";
import { Modal } from "@/components/ui/modal";
import { renderApp } from "@/test-support/render";

type Module = Awaited<ReturnType<typeof sendDialog.load>>;

function StandIn({
  open = false,
  onOpenChange,
  modelName,
}: ComponentProps<Module["SendToButtons"]>) {
  return (
    <Modal open={open} title="Prepare print" onClose={() => onOpenChange?.(false)}>
      <p>{modelName}</p>
      <input aria-label="Draft" />
    </Modal>
  );
}
const module: Module = { SendToButtons: StandIn };

function Page({ modelName = "Bracket" }: { modelName?: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <RevisionDeliveryActions onSend={() => setOpen(true)} />
      <DeferredSendDialog
        open={open}
        onOpenChange={setOpen}
        dialogTitle="Prepare print"
        modelName={modelName}
        gcodeFiles={[]}
        printerFiles={[]}
      />
    </>
  );
}

function setup(loaded: Module | null = null) {
  const download = Promise.withResolvers<Module>();
  vi.spyOn(sendDialog, "loaded").mockReturnValue(loaded);
  const load = vi.spyOn(sendDialog, "load").mockReturnValue(download.promise);
  return { ...renderApp(<Page />), download, load };
}
const prepare = () => screen.getByRole("button", { name: "Prepare print" });
const dialog = () => screen.findByRole("dialog", { name: "Prepare print" });
const closed = () => waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

afterEach(() => vi.restoreAllMocks());

describe("DeferredSendDialog", () => {
  it("downloads nothing while it stays closed", () => {
    const { load } = setup();
    expect(load).not.toHaveBeenCalled();
  });

  it.each([
    ["is pointed at", () => userEvent.hover(prepare())],
    ["gets keyboard focus", () => userEvent.tab()],
  ])("starts the download when its button %s", async (_case, approach) => {
    const { load } = setup();
    await approach();
    expect(load).toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("opens in the same step when its code is already here", async () => {
    setup(module);
    await userEvent.click(prepare());
    expect(screen.getByText("Bracket")).toBeInTheDocument();
  });

  it("shows the wait inside the dialog", async () => {
    const { download } = setup();
    await userEvent.click(prepare());
    expect((await dialog()).querySelector('[aria-busy="true"]')).not.toBeNull();

    download.resolve(module);

    expect(await screen.findByText("Bracket")).toBeInTheDocument();
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
  });

  it("returns focus to its button after a wait", async () => {
    const { download } = setup();
    await userEvent.click(prepare());
    download.resolve(module);
    await screen.findByText("Bracket");

    await userEvent.keyboard("{Escape}");

    await closed();
    expect(prepare()).toHaveFocus();
  });

  it("stays closed when it was dismissed before its code arrived", async () => {
    const { download } = setup();
    await userEvent.click(prepare());
    await dialog();
    await userEvent.keyboard("{Escape}");
    await closed();

    download.resolve(module);
    await download.promise;

    await closed();
    await userEvent.click(prepare());
    expect(await screen.findByText("Bracket")).toBeInTheDocument();
  });

  it("says so inside the dialog when its code cannot be downloaded", async () => {
    const { download } = setup();
    await userEvent.click(prepare());

    download.reject(new Error("missing chunk"));

    const alert = await within(await dialog()).findByRole("alert");
    expect(within(alert).getByRole("button", { name: "Reload page" })).toBeEnabled();
    await userEvent.keyboard("{Escape}");
    await closed();
    expect(prepare()).toHaveFocus();
  });

  it("keeps what the dialog holds between openings", async () => {
    const app = setup(module);
    await userEvent.click(prepare());
    await userEvent.type(screen.getByRole("textbox", { name: "Draft" }), "kept");
    const held = screen.getByText("Bracket");
    await userEvent.keyboard("{Escape}");

    app.rerender(<Page modelName="Hinge" />);
    await userEvent.click(prepare());

    expect(await screen.findByText("Hinge")).toBe(held);
    expect(screen.getByRole("textbox", { name: "Draft" })).toHaveValue("kept");
  });
});

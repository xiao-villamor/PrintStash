/** A person answers whether a completed print came out well, changes it or takes it back. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { PrintReviewControl } from "@/features/printers/outcomes";
import { json, renderApp, type RenderAppResult, type RouteTable } from "@/test-support/render";
import type { PrintJobState, PrintReviewRead } from "@/types";

const QUESTION = "Did it come out well?";
const PATH = "/api/v1/print-jobs/7/review";

const spaghetti: PrintReviewRead = {
  verdict: "bad",
  failure_category: "spaghetti",
  reviewed_at: "2026-12-28T10:00:00Z",
};
const good: PrintReviewRead = { ...spaghetti, verdict: "good", failure_category: null };

function renderReview(
  {
    review = null,
    can_review = true,
    state = "completed",
    variant = "prompt",
  }: {
    review?: PrintReviewRead | null;
    can_review?: boolean;
    state?: PrintJobState;
    variant?: "prompt" | "compact";
  } = {},
  routes: RouteTable = {},
) {
  return renderApp(
    <PrintReviewControl job={{ id: 7, state, review, can_review }} modelId={3} variant={variant} />,
    { routes },
  );
}

function answersSentTo(app: RenderAppResult) {
  return app.requestsWithMethod("PUT").map(({ url, body }) => ({ url, answer: JSON.parse(body) }));
}

describe("PrintReviewControl", () => {
  describe("asking", () => {
    it("records a good print in one click", async () => {
      const app = renderReview({}, { [`PUT ${PATH}`]: json(good) });

      await userEvent.click(screen.getByRole("button", { name: "Yes" }));

      await waitFor(() =>
        expect(answersSentTo(app)).toEqual([{ url: PATH, answer: { verdict: "good" } }]),
      );
    });

    it("records a bad print without naming a cause", async () => {
      const app = renderReview({}, { [`PUT ${PATH}`]: json(spaghetti) });

      await userEvent.click(screen.getByRole("button", { name: "No" }));
      const dialog = within(screen.getByRole("dialog", { name: QUESTION }));
      expect(dialog.getByRole("radio", { name: "No" })).toBeChecked();
      await userEvent.click(dialog.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(answersSentTo(app)).toEqual([{ url: PATH, answer: { verdict: "bad" } }]),
      );
    });

    it("records the cause a person picks", async () => {
      const app = renderReview({}, { [`PUT ${PATH}`]: json(spaghetti) });

      await userEvent.click(screen.getByRole("button", { name: "No" }));
      const dialog = within(screen.getByRole("dialog", { name: QUESTION }));
      await userEvent.click(dialog.getByRole("button", { name: "What went wrong? (optional)" }));
      await userEvent.click(screen.getByRole("option", { name: "Spaghetti" }));
      await userEvent.click(dialog.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(answersSentTo(app)).toEqual([
          { url: PATH, answer: { verdict: "bad", failure_category: "spaghetti" } },
        ]),
      );
    });

    it("leaves the print unanswered when the dialog is cancelled", async () => {
      const app = renderReview();

      await userEvent.click(screen.getByRole("button", { name: "No" }));
      await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      expect(app.requestsWithMethod("PUT")).toHaveLength(0);
      expect(screen.getByRole("group", { name: QUESTION })).toBeVisible();
    });

    it("needs a choice before a row can be saved", async () => {
      renderReview({ variant: "compact" });

      await userEvent.click(screen.getByRole("button", { name: QUESTION }));

      const dialog = within(screen.getByRole("dialog", { name: QUESTION }));
      expect(dialog.getByRole("button", { name: "Save" })).toBeDisabled();
      await userEvent.click(dialog.getByRole("radio", { name: "Yes" }));
      expect(dialog.getByRole("button", { name: "Save" })).toBeEnabled();
    });

    it.each(["prompt", "compact"] as const)(
      "offers a partial result for a cancelled print in a %s view",
      async (variant) => {
        const app = renderReview({ variant, state: "cancelled" }, { [`PUT ${PATH}`]: json(good) });
        expect(screen.queryByText(QUESTION)).not.toBeInTheDocument();
        expect(screen.queryByRole("group")).not.toBeInTheDocument();

        await userEvent.click(screen.getByRole("button", { name: "Record partial result" }));
        const partial = "Is the partial print usable?";
        const dialog = within(screen.getByRole("dialog", { name: partial }));
        expect(dialog.getByRole("radiogroup", { name: partial })).toBeVisible();
        await userEvent.click(dialog.getByRole("radio", { name: "Yes" }));
        await userEvent.click(dialog.getByRole("button", { name: "Save" }));

        await waitFor(() =>
          expect(answersSentTo(app)).toEqual([{ url: PATH, answer: { verdict: "good" } }]),
        );
      },
    );

    it("suggests No for a failed print", async () => {
      renderReview({ variant: "compact", state: "failed" });

      await userEvent.click(screen.getByRole("button", { name: QUESTION }));

      const dialog = within(screen.getByRole("dialog", { name: QUESTION }));
      expect(dialog.getByRole("radio", { name: "No" })).toBeChecked();
      expect(dialog.getByRole("button", { name: "Save" })).toBeEnabled();
    });

    it("keeps the draft when the server refuses the answer", async () => {
      renderReview(
        {},
        {
          [`PUT ${PATH}`]: json({ detail: "review_belongs_to_build" }, 409),
        },
      );

      await userEvent.click(screen.getByRole("button", { name: "No" }));
      await userEvent.click(screen.getByRole("button", { name: "Save" }));

      expect(
        await screen.findByText("The pieces confirmed in the build already answer this."),
      ).toBeVisible();
      expect(screen.getByRole("dialog", { name: QUESTION })).toBeVisible();
    });
  });

  describe("an answer", () => {
    it("starts its edit from what was saved", async () => {
      const app = renderReview({ review: spaghetti }, { [`PUT ${PATH}`]: json(good) });

      await userEvent.click(
        screen.getByRole("button", { name: "Edit answer: Came out badly · Spaghetti" }),
      );
      const dialog = within(screen.getByRole("dialog", { name: QUESTION }));
      expect(dialog.getByRole("radio", { name: "No" })).toBeChecked();
      expect(dialog.getByRole("button", { name: "Save" })).toBeDisabled();
      await userEvent.click(dialog.getByRole("radio", { name: "Yes" }));
      await userEvent.click(dialog.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(answersSentTo(app)).toEqual([{ url: PATH, answer: { verdict: "good" } }]),
      );
    });

    it("drops its cause", async () => {
      const app = renderReview({ review: spaghetti }, { [`PUT ${PATH}`]: json(spaghetti) });

      await userEvent.click(screen.getByRole("button", { name: /^Edit answer/ }));
      const dialog = within(screen.getByRole("dialog", { name: QUESTION }));
      await userEvent.click(dialog.getByRole("button", { name: "What went wrong? (optional)" }));
      await userEvent.click(screen.getByRole("button", { name: "Not specified" }));
      await userEvent.click(dialog.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(answersSentTo(app)).toEqual([{ url: PATH, answer: { verdict: "bad" } }]),
      );
    });

    it("can be removed", async () => {
      const app = renderReview({ review: good }, { [`DELETE ${PATH}`]: json(null, 204) });

      await userEvent.click(screen.getByRole("button", { name: "Edit answer: Came out well" }));
      await userEvent.click(screen.getByRole("button", { name: "Remove answer" }));

      await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    });
  });

  describe("a person who may not answer", () => {
    it("reads the answer without a control", () => {
      renderReview({ review: spaghetti, can_review: false });

      expect(screen.getByText("Came out badly · Spaghetti")).toBeVisible();
      expect(screen.queryByRole("button")).not.toBeInTheDocument();
    });

    it("is not asked", () => {
      renderReview({ can_review: false });

      expect(screen.queryByText(QUESTION)).not.toBeInTheDocument();
    });
  });
});

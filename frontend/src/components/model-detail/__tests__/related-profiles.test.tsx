/** Capture dates follow the app language, not the browser language. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RelatedProfiles } from "@/components/model-detail/related-profiles";
import type { RelatedProfile } from "@/components/model-detail/use-related-profiles";
import { json, renderApp } from "@/test-support/render";

describe("RelatedProfiles", () => {
  it("shows capture dates in the app locale", async () => {
    const profile: RelatedProfile = {
      model_id: 1,
      model_name: "Bracket",
      file_id: 7,
      filename: "bracket.3mf",
      provider: "makerworld",
      captured_at: "2026-01-19T13:49:50Z",
      profile: { id: "prototype", name: "Prototype", origin: "provider" },
    };
    renderApp(<RelatedProfiles modelId={1} />, {
      locale: "de",
      routes: {
        "GET /api/v1/models/1/related-profiles": json({ items: [profile], has_more: false }),
      },
    });

    const date = await screen.findByText(new Date(profile.captured_at).toLocaleDateString("de"));
    expect(date).toHaveAttribute("datetime", profile.captured_at);
  });
});

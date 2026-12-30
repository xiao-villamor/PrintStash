/** A failed read offers its Retry in the language the reader chose. */
import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setLocale } from "@/lib/locale";
import { ErrorState } from "../error-state";

afterEach(() => setLocale("en"));

describe("ErrorState", () => {
  it("localizes the retry it offers by default", () => {
    setLocale("es");
    render(<ErrorState message="Sin respuesta" onRetry={vi.fn<() => void>()} />);

    expect(screen.getByRole("button", { name: "Reintentar" })).toBeVisible();
  });

  it("keeps the label a screen gives it", () => {
    setLocale("es");
    render(
      <ErrorState
        message="Sin respuesta"
        onRetry={vi.fn<() => void>()}
        retryLabel="Leer otra vez"
      />,
    );

    expect(screen.getByRole("button", { name: "Leer otra vez" })).toBeVisible();
  });
});

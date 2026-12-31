/**
 * A manufacturing run counts confirmed pieces and retains the previous print.
 * The real API cancels queued jobs to model interrupted attempts; all result
 * confirmation and replacement planning happens through browser controls.
 */
import { test, expect } from "./helpers";
import { collapseNavigationSidebar, modelCard, uploadGcodeModel } from "./util";

const API = `http://127.0.0.1:${process.env.PLAYWRIGHT_REAL_API_PORT ?? 8410}/api/v1`;

test.describe("Multipart manufacturing", () => {
  test("three usable legs leave one replacement with both attempts retained", async ({ page }) => {
    const name = `Table legs ${Date.now()}`;
    await uploadGcodeModel(page, name);
    const href = await modelCard(page, name).getAttribute("href");
    expect(href).toBeTruthy();
    const modelId = Number(new URL(href!, page.url()).pathname.split("/").pop());
    const model = await (await page.request.get(`${API}/models/${modelId}`)).json();
    const revision = model.files.find((file: { file_type: string }) => file.file_type === "gcode");
    const created = await page.request.post(`${API}/multipart-models`, { data: { name } });
    expect(created.status()).toBe(201);
    const composition = await created.json();
    const saved = await page.request.put(`${API}/multipart-models/${composition.id}`, {
      headers: {
        "If-Match": `"multipart-${composition.id}-e${composition.edit_epoch}-v${composition.edit_version}"`,
        "X-PrintStash-Edit-Contract": "conditional-v1",
      },
      data: { parts: [{ name: "Leg", quantity: 4, choices: [{ model_id: modelId }] }] },
    });
    expect(saved.ok()).toBeTruthy();
    await page.goto(`/multipart-models/${composition.id}`);
    await expect(page.getByRole("link", { name: "Build history", exact: true })).toHaveAttribute(
      "href",
      `/builds?set=${composition.id}`,
    );
    await page.getByRole("link", { name: "Create build", exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`/builds\\?multipart=${composition.id}$`));
    await expect(page.getByLabel("Build name")).toHaveValue(name);
    await page.getByRole("button", { name: "Create build" }).click();
    await expect(page).toHaveURL(/\/builds\/\d+$/);
    const buildId = Number(new URL(page.url()).pathname.split("/").pop());
    const part = page.getByRole("region", { name: "Leg", exact: true });
    await expect(part.getByText("4 missing", { exact: true })).toBeVisible();
    await part.getByLabel("Revision for the next jobs").selectOption(String(revision.id));
    await part.getByLabel("Pieces produced by this file").fill("4");
    await expect(part.getByLabel("Print jobs to queue")).toHaveValue("1");
    const [queued] = await Promise.all([
      page.waitForResponse((response) => {
        const path = new URL(response.url()).pathname;
        return (
          response.request().method() === "POST" &&
          path.startsWith(`/api/v1/multipart-builds/${buildId}/parts/`) &&
          path.endsWith("/queue")
        );
      }),
      part.getByRole("button", { name: "Queue pieces" }).click(),
    ]);
    expect(queued.ok(), await queued.text()).toBe(true);
    await expect(part.getByRole("form", { name: /Job #/ })).toHaveCount(1);
    const first = await (await page.request.get(`${API}/multipart-builds/${buildId}`)).json();
    expect(first.parts[0].attempts).toHaveLength(1);
    const firstJob = first.parts[0].attempts[0].job_id;
    const cancelled = await page.request.delete(`${API}/fleet/queue/${firstJob}`);
    expect(cancelled.ok()).toBeTruthy();
    await page.getByRole("button", { name: "Refresh" }).click();
    const firstAttempt = part.getByRole("form", { name: `Job #${firstJob}` });
    await firstAttempt.getByLabel("Confirmed usable").fill("3");
    // A second inspection confirms two pieces while this editor still has three.
    const concurrent = await (await page.request.get(`${API}/multipart-builds/${buildId}`)).json();
    const attempt = concurrent.parts[0].attempts[0];
    expect(
      (
        await page.request.post(
          `${API}/multipart-builds/${buildId}/attempts/${attempt.id}/confirm`,
          {
            data: {
              version: attempt.version,
              valid_units: 2,
              idempotency_key: crypto.randomUUID(),
            },
          },
        )
      ).ok(),
    ).toBeTruthy();
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(firstAttempt.getByRole("button", { name: "Correct result" })).toBeDisabled();
    await expect(firstAttempt.getByLabel("Confirmed usable")).toHaveValue("3");
    await firstAttempt.getByRole("button", { name: "Review latest version" }).click();
    await firstAttempt.getByRole("button", { name: "Correct result" }).click();
    await expect(part.getByText("1 missing", { exact: true })).toBeVisible();
    await part.getByLabel("Pieces produced by this file").fill("1");
    await expect(part.getByLabel("Print jobs to queue")).toHaveValue("1");
    await part.getByRole("button", { name: "Queue pieces" }).click();
    await expect(part.getByRole("form", { name: /Job #/ })).toHaveCount(2);
    const replacement = await (await page.request.get(`${API}/multipart-builds/${buildId}`)).json();
    const secondJob = replacement.parts[0].attempts[1].job_id;
    expect(secondJob).not.toBe(firstJob);
    expect((await page.request.delete(`${API}/fleet/queue/${secondJob}`)).ok()).toBeTruthy();
    await page.getByRole("button", { name: "Refresh" }).click();
    const secondAttempt = part.getByRole("form", { name: `Job #${secondJob}` });
    await secondAttempt.getByLabel("Confirmed usable").fill("1");
    await secondAttempt.getByRole("button", { name: "Confirm result" }).click();
    await expect(page.getByText("All required pieces confirmed", { exact: true })).toBeVisible();
    await expect(part.getByText("0 missing", { exact: true })).toBeVisible();
    await expect(firstAttempt.getByLabel("Confirmed usable")).toHaveValue("3");
    await expect(part.getByRole("form", { name: /Job #/ })).toHaveCount(2);
  });

  test("a saved plan is still there when the build is opened again", async ({ page }) => {
    const name = `Planned legs ${Date.now()}`;
    await uploadGcodeModel(page, name);
    const href = await modelCard(page, name).getAttribute("href");
    const modelId = Number(new URL(href!, page.url()).pathname.split("/").pop());
    const added = await page.request.post(`${API}/printers`, {
      data: {
        name: `${name} printer`,
        provider: "moonraker",
        moonraker_url: `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530}`,
      },
    });
    expect(added.status()).toBe(201);
    const printerId = String((await added.json()).id);
    const composition = await (
      await page.request.post(`${API}/multipart-models`, { data: { name } })
    ).json();
    const saved = await page.request.put(`${API}/multipart-models/${composition.id}`, {
      headers: {
        "If-Match": `"multipart-${composition.id}-e${composition.edit_epoch}-v${composition.edit_version}"`,
        "X-PrintStash-Edit-Contract": "conditional-v1",
      },
      data: { parts: [{ name: "Leg", quantity: 6, choices: [{ model_id: modelId }] }] },
    });
    expect(saved.ok()).toBeTruthy();
    await page.goto(`/builds?multipart=${composition.id}`);
    await page.getByRole("button", { name: "Create build" }).click();
    await expect(page).toHaveURL(/\/builds\/\d+$/);

    const part = page.getByRole("region", { name: "Leg", exact: true });
    await part.getByLabel("Pieces produced by this file").fill("4");
    await expect(part.getByLabel("Print jobs to queue")).toHaveValue("2");
    await part.getByRole("combobox", { name: "Printer", exact: true }).selectOption(printerId);
    await part.getByRole("button", { name: "Save plan" }).click();
    await expect(part.getByText("Plan saved", { exact: true })).toBeVisible();

    await page.reload();
    await expect(part.getByLabel("Pieces produced by this file")).toHaveValue("4");
    await expect(part.getByLabel("Print jobs to queue")).toHaveValue("2");
    await expect(part.getByRole("combobox", { name: "Printer", exact: true })).toHaveValue(
      printerId,
    );
    await expect(part.getByText(/^I confirm 2 extra pieces/)).toBeVisible();
    await expect(part.getByText("Plan saved", { exact: true })).toBeVisible();
  });

  test("pieces limited to a printer group never leave it", async ({ page }) => {
    const name = `Grouped legs ${Date.now()}`;
    const group = `Group ${Date.now()}`;
    await uploadGcodeModel(page, name);
    const href = await modelCard(page, name).getAttribute("href");
    const modelId = Number(new URL(href!, page.url()).pathname.split("/").pop());
    const url = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530}`;
    const added = await page.request.post(`${API}/printers`, {
      data: { name: `${name} outside`, provider: "moonraker", moonraker_url: url },
    });
    expect(added.status()).toBe(201);
    const outsideId = (await added.json()).id;
    const inside = await page.request.post(`${API}/printers`, {
      data: {
        name: `${name} inside`,
        provider: "moonraker",
        moonraker_url: "http://127.0.0.1:9",
        group,
      },
    });
    expect(inside.status(), await inside.text()).toBe(201);
    const insideId = (await inside.json()).id;
    const composition = await (
      await page.request.post(`${API}/multipart-models`, { data: { name } })
    ).json();
    const saved = await page.request.put(`${API}/multipart-models/${composition.id}`, {
      headers: {
        "If-Match": `"multipart-${composition.id}-e${composition.edit_epoch}-v${composition.edit_version}"`,
        "X-PrintStash-Edit-Contract": "conditional-v1",
      },
      data: { parts: [{ name: "Leg", quantity: 2, choices: [{ model_id: modelId }] }] },
    });
    expect(saved.ok()).toBeTruthy();
    await page.goto(`/builds?multipart=${composition.id}`);
    await page.getByRole("button", { name: "Create build" }).click();
    await expect(page).toHaveURL(/\/builds\/\d+$/);
    const buildUrl = page.url();

    const part = page.getByRole("region", { name: "Leg", exact: true });
    const destination = part.getByRole("combobox", { name: "Printer", exact: true });
    await destination.selectOption({ label: group });
    await part.getByRole("button", { name: "Save plan" }).click();
    await expect(part.getByText("Plan saved", { exact: true })).toBeVisible();
    await page.reload();
    await expect(destination).toHaveValue(`group:${group}`);

    await part.getByRole("button", { name: "Queue pieces" }).click();
    const attempts = part.getByRole("form", { name: /Job #/ });
    await expect(attempts).toHaveCount(2);
    await expect(attempts.first()).toContainText(`Unassigned · ${group}`);
    await expect(attempts.first()).toContainText("Queued");
    await expect(part.getByText("Left to queue").locator("xpath=following-sibling::dd")).toHaveText(
      "0",
    );
    await expect(part.getByRole("checkbox", { name: /extra piece/ })).toHaveCount(0);
    await expect(destination).toHaveValue(`group:${group}`);
    const evidence = process.env.PLAYWRIGHT_EVIDENCE_DIR;
    if (evidence) {
      await collapseNavigationSidebar(page);
      await attempts.first().scrollIntoViewIfNeeded();
      await page.screenshot({ path: `${evidence}/build-group-routing.png` });
    }
    const buildId = Number(new URL(buildUrl).pathname.split("/").pop());
    const build = await (await page.request.get(`${API}/multipart-builds/${buildId}`)).json();
    for (const { job } of build.parts[0].attempts) {
      expect(job.target_group).toBe(group);
      expect(job.printer_id).not.toBe(outsideId);
    }

    await page.goto(`/multipart-models/${composition.id}`);
    await page.getByRole("link", { name: "Build history", exact: true }).click();
    const history = page.getByRole("region", { name: "Build history" });
    await expect(history.getByText(`Source multipart set: ${name}`)).toBeVisible();
    await expect(history.getByRole("listitem")).toHaveCount(1);
    if (evidence) await page.screenshot({ path: `${evidence}/build-history-of-one-set.png` });
    for (const { job_id } of build.parts[0].attempts)
      await page.request.delete(`${API}/fleet/queue/${job_id}`);
    for (const id of [outsideId, insideId]) await page.request.delete(`${API}/printers/${id}`);
  });
});

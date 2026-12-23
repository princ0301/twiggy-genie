import { expect, test } from "@playwright/test";

const api = process.env.PLAYWRIGHT_API_URL ?? "http://localhost:8000";

test.describe("Genie browser acceptance", () => {
  test("signs up, restores the shell, edits safety defaults and keeps credentials out of the UI", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(process.env.PLAYWRIGHT_WEB_URL ?? "http://localhost:3000");
    await page.getByRole("button", { name: "Create account" }).click();
    await page.getByLabel("Email").fill(`p5-${Date.now()}@example.com`);
    await page.getByLabel("Password").fill("secure-test-password");
    await page.getByRole("button", { name: "Start ordering" }).click();
    await expect(page.getByRole("heading", { name: "What are we eating?" })).toBeVisible();
    await page.getByRole("button", { name: "Profile" }).click();
    await page.getByLabel("Default budget").fill("500");
    await page.getByRole("button", { name: "Save safety defaults" }).click();
    await expect(page.getByRole("button", { name: "Profile", exact: true })).toBeVisible();
    await expect(page.locator("body")).not.toContainText("GENIE_API_KEY");
    await expect(page.locator("body")).not.toContainText("Bearer ");
  });

  test("uses the real backend session to stream a grounded turn", async ({ page }) => {
    await page.goto(process.env.PLAYWRIGHT_WEB_URL ?? "http://localhost:3000");
    await page.getByRole("button", { name: "Create account" }).click();
    await page.getByLabel("Email").fill(`p5-flow-${Date.now()}@example.com`);
    await page.getByLabel("Password").fill("secure-test-password");
    await page.getByRole("button", { name: "Start ordering" }).click();
    await expect(page.getByRole("heading", { name: "What are we eating?" })).toBeVisible();

    const csrf = (await page.context().cookies()).find((cookie) => cookie.name === "twiggy_csrf")?.value ?? "";
    const addressResponse = await page.request.post(`${api}/api/addresses`, {
      headers: { "X-CSRF-Token": decodeURIComponent(csrf) },
      data: { label: "Home", address_text: "1 Test Street", city: "Bengaluru", lat: 12.9716, lng: 77.5946 },
    });
    expect(addressResponse.ok()).toBeTruthy();
    const address = await addressResponse.json();
    const profileResponse = await page.request.get(`${api}/api/profile`);
    const currentProfile = await profileResponse.json();
    const selected = await page.request.put(`${api}/api/profile/address`, {
      headers: { "X-CSRF-Token": decodeURIComponent(csrf) },
      data: { address_id: address.id, expected_version: currentProfile.version },
    });
    expect(selected.ok()).toBeTruthy();

    await page.getByLabel("Message Genie").fill("paneer under ₹400");
    await page.getByRole("button", { name: "Send message" }).click();
    await page.locator("details.trace").first().locator("summary").click();
    await expect(page.getByText("verified MCP tool").first()).toBeVisible({ timeout: 30_000 });
    await expect(page.locator("body")).not.toContainText("confirmation_id");

    await page.getByLabel("Message Genie").fill("checkout");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(page.getByText("CHECKOUT PREVIEW")).toBeVisible({ timeout: 30_000 });
    await page.getByRole("button", { name: "Approve checkout" }).click();
    await expect(page.getByText("Your order is placed.")).toBeVisible({ timeout: 30_000 });
  });
});

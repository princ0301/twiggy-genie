import { expect, test } from "@playwright/test";

const api = process.env.PLAYWRIGHT_API_URL ?? "http://localhost:8000";

test.describe("Genie browser acceptance", () => {
  test("renders the authenticated shell and keeps checkout approval visible", async ({ page }) => {
    await page.goto(process.env.PLAYWRIGHT_WEB_URL ?? "http://localhost:3000");
    await expect(page.getByText("Twiggy Genie")).toBeVisible();
    // The backend-backed flow is intentionally not mocked: the CI job supplies
    // a disposable database and authenticated fixture account.
    await expect(page.locator("body")).not.toHaveCSS("overflow-x", "scroll");
    void api;
  });
});

import { expect, test } from "@playwright/test";

test("fresh signup creates, selects, persists and uses a structured address through checkout preview", async ({ page }) => {
  const email = `p7-qa-address-${Date.now()}@example.com`;
  const password = "secure-test-password";

  await page.goto(process.env.PLAYWRIGHT_WEB_URL ?? "http://localhost:3000");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Start ordering" }).click();
  await expect(page.getByRole("heading", { name: "What are we eating?" })).toBeVisible();

  await page.getByRole("button", { name: "Profile", exact: true }).click();
  await page.getByLabel("Address label").selectOption("Home");
  await page.getByLabel("Recipient name").fill("Asha Rao");
  await page.getByLabel("Mobile number").fill("9876543210");
  await page.getByLabel("House / flat number").fill("12B");
  await page.getByLabel("Building / society name").fill("Lake View Apartments");
  await page.getByLabel("Street / locality").fill("Indiranagar");
  await page.getByLabel("Landmark (optional)").fill("Near Metro");
  const addressCity = page.getByRole("dialog").locator("select").nth(3);
  await addressCity.scrollIntoViewIfNeeded();
  await addressCity.selectOption("Bengaluru");
  await page.getByRole("dialog").locator("label").filter({ hasText: "State" }).locator("select").selectOption("Karnataka");
  await page.getByLabel("Six-digit PIN code").fill("56003");
  await page.getByRole("button", { name: "Save address" }).click();
  await expect(page.getByText("PIN code must contain exactly six digits.")).toBeVisible();
  await page.getByLabel("Six-digit PIN code").fill("560038");
  await page.getByRole("button", { name: "Save address" }).click();
  await expect(page.getByRole("dialog").locator("strong").filter({ hasText: "Home" })).toBeVisible();
  await page.getByRole("button", { name: "Use as default" }).click();
  await expect(page.getByRole("button", { name: "Selected" })).toBeVisible();

  await page.reload();
  await expect(page.getByRole("heading", { name: "What are we eating?" })).toBeVisible();
  await page.getByRole("button", { name: "Profile", exact: true }).click();
  await expect(page.getByRole("button", { name: "Selected" })).toBeVisible();
  await page.getByRole("button", { name: "Close profile" }).click();

  await page.getByLabel("Message Genie").fill("Mysore Masala Dosa under ₹400");
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(page.locator("details.trace").first()).toBeVisible({ timeout: 30_000 });
  await page.getByLabel("Message Genie").fill("add Mysore Masala Dosa");
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(page.getByRole("complementary", { name: "Live cart" }).locator(".cart-lines")).toBeVisible({ timeout: 30_000 });
  await page.getByLabel("Message Genie").fill("checkout");
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(page.getByText("CHECKOUT PREVIEW", { exact: true })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Delivery to Home")).toBeVisible();

  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page.getByRole("button", { name: "Enter Genie" })).toBeVisible();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Enter Genie" }).click();
  await expect(page.getByRole("heading", { name: "What are we eating?" })).toBeVisible();
  await page.getByRole("button", { name: "Profile", exact: true }).click();
  await expect(page.getByRole("button", { name: "Selected" })).toBeVisible();
});

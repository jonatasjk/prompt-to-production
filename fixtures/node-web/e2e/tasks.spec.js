import { expect, test } from "@playwright/test";

test("a new task is still there after a reload", async ({ page }) => {
  const title = `Task ${Date.now()}`;
  await page.goto("/");
  await page.getByLabel("New task").fill(title);
  await page.getByRole("button", { name: "Add" }).click();
  await expect(page.getByRole("listitem").filter({ hasText: title })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("listitem").filter({ hasText: title })).toBeVisible();
});

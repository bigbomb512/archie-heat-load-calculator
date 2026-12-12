import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, summary, updateTodo, projectId } from "./review-desk-fixtures.mjs";

test("coverage shows five tones and filters Questions without a strip list", async ({ page }) => {
  await mockDesk(page);
  await openDesk(page);
  const cells = page.locator("[data-coverage] [data-filter]");
  await expect(cells).toHaveCount(5);
  for (const [index, tone] of ["warn", "ok", "stop", "ok", "todo"].entries()) await expect(cells.nth(index)).toHaveClass(new RegExp(`\\b${tone}\\b`));
  await expect(page.locator("[data-answer-total]")).toHaveClass(/hollow/);
  await expect(page.locator("[data-answer-total]")).toHaveText("5.9 kW");
  await expect(page.locator("[data-todo-toggle], [data-todo-list]")).toHaveCount(0);
  await page.getByRole("button", { name: /Windows 1 of 3/ }).click();
  await expect(page.locator("[data-desk-pane] [data-todo]")).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Show all", exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Show all", exact: true }).click();
  await expect(page.locator("[data-desk-pane] [data-todo]")).toHaveCount(1);
});
test("coverage carries a filter from Report to Review", async ({ page }) => {
  await mockDesk(page);
  await openDesk(page, "results");
  await page.locator('[data-filter="windows"]').click();
  await expect(page).toHaveURL(new RegExp(`/job/${projectId}/rooms$`));
  await expect(page.locator('[data-filter="windows"]')).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("[data-desk-pane] [data-todo]")).toHaveCount(0);
});
test("the fixed save bar posts one update and disappears once current", async ({ page }) => {
  let stale = true;
  const posts = await mockDesk(page, { data: () => summary({ answer: { ...summary().answer, state: stale ? "stale" : "current" }, todos: stale ? [updateTodo] : [] }) });
  await openDesk(page);
  const bar = page.locator(".job-answer [data-save-bar]");
  await expect(bar).toBeVisible();
  await expect(bar).toContainText("Saved changes are kept; the load hasn't been updated yet.");
  await expect(page.locator('[data-action="recalculate"]')).toHaveCount(1);
  stale = false;
  await bar.getByRole("button", { name: "Update the load" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ project_id: projectId, phase: "full", reviewer: "To-do list" });
  await expect(page.locator("[data-save-bar]")).toHaveCount(0);
});
test("a missing saved total never becomes zero", async ({ page }) => {
  await mockDesk(page, { data: summary({ answer: { state: "current", total_kw: null, ready_for_sizing: false } }) });
  await openDesk(page);
  await expect(page.locator("[data-answer-total]")).toHaveText("Not calculated");
  await expect(page.locator("[data-answer-total]")).not.toHaveClass(/hollow/);
});

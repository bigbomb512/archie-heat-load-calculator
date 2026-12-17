import { expect, test } from "@playwright/test";

const pdf = { name: "sample.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4") };

test("upload goes to the check screen, not the read", async ({ page }) => {
  const forbidden = [];
  const posts = [];
  page.on("request", (request) => {
    const url = request.url();
    if (url.includes("/api/page-reading") || (url.includes("/api/drawing-tasks") && request.method() === "POST")) {
      forbidden.push(url);
    }
  });
  await page.route("**/api/upload", (route) => route.fulfill({ json: { id: "job-1" } }));
  await page.route("**/api/new-job**", (route) => {
    if (route.request().method() === "POST") posts.push(route.request().postDataJSON());
    return route.fulfill({ json: { awaiting_start: true, status: "running" } });
  });
  await page.goto("/?preview=1#/new-job");
  await page.locator("#job-pdf").setInputFiles(pdf);
  await expect(page).toHaveURL(/#\/job\/job-1\/check$/);
  expect(posts).toEqual([{ project_id: "job-1" }]);
  expect(forbidden).toEqual([]);
});

test("upload page has no dark panel", async ({ page }) => {
  await page.goto("/?preview=1#/new-job");
  const zone = page.locator("#job-drop");
  await expect(zone).toBeVisible();
  await expect(zone).toHaveCSS("background-color", "rgb(255, 255, 255)");
  await expect(zone).toHaveCSS("border-top-style", "dashed");
  await expect(page.locator('.job-header a[href="#/jobs"]', { hasText: "Back to Jobs" })).toBeVisible();
  await expect(page.locator(".job-new-lede")).toContainText("nothing goes to the AI until you press Start");
});

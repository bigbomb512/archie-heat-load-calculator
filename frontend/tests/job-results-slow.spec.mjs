import { expect, test } from "@playwright/test";

// Task 3.5: the Report page's sections said a bare "Loading…" while their reads were slow (the setpoint comparison
// took about 15 s on its first view, and the architect list waited for the whole range run).
const projectId = "slow-sections-job";
const plan = {
  project_id: projectId,
  status: { id: projectId, dwelling: true, results_ready: true, result_stale: false, phase1_complete: true, phase2_complete: true, needs_you: { phase2: 0 } },
  pages: [], outlines: [],
  rooms: [{ room_id: "room-1", name: "Family", display_name: "Family", kind: "comfort", included: true, area_m2: 40, final_kw: 9.5 }],
  final_report: { included_scope_peak: { final_design_total_kw: 9.5, safety_factor: 1 }, room_peaks: [] },
};
const list = {
  items: [{ id: "windows", label: "Window glass", question: "What glazing is specified?", answer_kind: "glazing", status: "open", swing_kw: null, changes_unit: false, why: "" }],
  open_count: 1, unit_changing_open: 0, constructions: { wall: [], roof: [] },
  email: { subject: "Questions", body: "1. What glazing is specified?" },
};
const SECTIONS = ["[data-unit-sizes-body]", "[data-range-body]", "[data-architect-body]", "[data-setpoint-body]", "[data-heating-body]"];

async function routes(page, { delayMs = 0, range = { status: "not_calculated", reason: "n/a" } } = {}) {
  const slow = (json) => async (route) => {
    await new Promise((resolve) => setTimeout(resolve, delayMs));
    await route.fulfill({ json }).catch(() => {});
  };
  await page.route("**/api/projects", (route) => route.fulfill({ json: [{ id: projectId, name: "Slow job", results_ready: true }] }));
  await page.route("**/api/job-plan?**", (route) => route.fulfill({ json: plan }));
  await page.route("**/api/result-status?**", (route) => route.fulfill({ json: {} }));
  await page.route("**/api/unit-sizes?**", slow({ status: "not_calculated", reason: "Sizes stub." }));
  await page.route("**/api/assumption-range?**", slow(range));
  await page.route("**/api/architect-questions**", slow(list));
  await page.route("**/api/setpoint-comparison?**", slow({ status: "not_calculated", reason: "Comparison stub." }));
  await page.route("**/api/heating-summary?**", slow({ status: "not_calculated", reason: "Heating stub." }));
}

test("a section still waiting after 2 s says what it is waiting for, never a bare Loading…", async ({ page }) => {
  await routes(page, { delayMs: 6000 });
  await page.goto(`/?preview=1#/job/${projectId}/results`);
  await expect(page.locator("[data-setpoint-body]")).toBeVisible();
  await page.waitForTimeout(2500);
  for (const selector of SECTIONS) {
    const text = (await page.locator(selector).innerText()).trim();
    expect(text, selector).not.toBe("Loading…");
    expect(text, selector).not.toMatch(/^Loading/);
    expect(text.length, selector).toBeGreaterThan(20);
  }
  await expect(page.locator("[data-setpoint-body]")).toContainText("about 15 seconds");
  await expect(page.locator("[data-setpoint-body]")).toContainText("Comparison stub.", { timeout: 10000 });
  await expect(page.locator("[data-unit-sizes-body]")).toContainText("Sizes stub.");
  await expect(page.locator("[data-heating-body]")).toContainText("Heating stub.");
});

test("the heating result doesn't wait for the setpoint comparison", async ({ page }) => {
  await routes(page);
  await page.route("**/api/setpoint-comparison?**", () => {}); // never answers
  await page.goto(`/?preview=1#/job/${projectId}/results`);
  await expect(page.locator("[data-heating-body]")).toContainText("Heating stub.");
});

test("the architect list shows while the range is still being worked out", async ({ page }) => {
  await routes(page, { range: { status: "running", done: 1, total: 7 } });
  await page.goto(`/?preview=1#/job/${projectId}/results`);
  await expect(page.locator('[data-range-state="running"]')).toBeVisible();
  await expect(page.locator("[data-architect-panel] [data-architect-item]")).toHaveCount(1);
});

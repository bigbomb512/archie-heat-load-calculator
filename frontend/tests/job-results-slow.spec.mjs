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

// Fix wave C, finding G. When the range finishes, the architect list is read again and shown with the swings. Typing
// started while that read was out was wiped by the new list; and a focused list button (not a text field) stopped
// the swings from ever showing.
async function rangeThatFinishes(page, { secondListDelayMs = 0 } = {}) {
  const state = { rangeReads: 0, listReads: 0 };
  await routes(page);
  await page.route("**/api/assumption-range?**", (route) => {
    state.rangeReads += 1;
    return route.fulfill({ json: state.rangeReads === 1 ? { status: "running", done: 1, total: 7 }
      : { status: "calculated", saved_kw: 9.5, low_kw: 8.9, high_kw: 10.7, unit: "10 kW", unknowns: [], basis: "One at a time." } });
  });
  await page.route("**/api/architect-questions**", async (route) => {
    state.listReads += 1;
    if (state.listReads === 1) return route.fulfill({ json: list });
    await new Promise((resolve) => setTimeout(resolve, secondListDelayMs));
    await route.fulfill({ json: { ...list, items: [{ ...list.items[0], swing_kw: 1.2 }] } }).catch(() => {});
  });
  return state;
}

test("an answer typed while the finished range's list is read is not wiped", async ({ page }) => {
  const state = await rangeThatFinishes(page, { secondListDelayMs: 2500 });
  await page.goto(`/?preview=1#/job/${projectId}/results`);
  const item = page.locator('[data-architect-item="windows"]');
  await expect(item).toHaveCount(1);
  await expect.poll(() => state.listReads, { timeout: 10000 }).toBe(2);   // the range finished: the list is being read
  await item.locator("summary").click();
  await item.locator('input[name="value"]').fill("Double glazed, low-e");
  await page.locator("body").click({ position: { x: 1, y: 1 } });   // focus leaves the field; the form stays open
  await page.waitForTimeout(3500);
  await expect(item.locator('input[name="value"]')).toHaveValue("Double glazed, low-e");
});

test("the swings show when the range finishes though a list button has focus", async ({ page }) => {
  await rangeThatFinishes(page);
  await page.goto(`/?preview=1#/job/${projectId}/results`);
  const item = page.locator('[data-architect-item="windows"]');
  await expect(item).toHaveCount(1);
  await item.locator("[data-architect-toggle]").focus();
  await expect(page.locator("[data-architect-body]")).toContainText("up to 1.2 kW", { timeout: 10000 });
});

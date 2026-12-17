import { expect, test } from "@playwright/test";

const job = (id, address, load, extra = {}) => ({
  id, name: `${id}.pdf`, address, cooling_load_kw: load,
  cooling_load_kind: load == null ? "none" : "final", result_stale: false,
  can_edit: true, created_at: "2026-11-01", needs_you: { phase1: 1 }, ...extra,
});

async function openJobs(page) {
  const jobs = [
    job("new-run", "139A Burns Road, Turramurra NSW 2074", 37.52, {
      earlier_runs: [job("old-run", "139A Burns Road, Turramurra", 30.15, { result_stale: true })],
    }),
    job("building", "1 Main St, Ryde", 12.34, { cooling_load_kind: "building_only" }),
    job("unknown", "", null),
  ];
  const group = () => {
    const active = jobs.filter((item) => !item.archived).map((item) => ({
      ...item, earlier_runs: (item.earlier_runs || []).filter((earlier) => !earlier.archived),
    }));
    const archived = jobs.flatMap((item) => [item, ...(item.earlier_runs || [])])
      .filter((item) => item.archived).map((item) => ({ ...item, earlier_runs: [] }));
    return [...active, ...archived];
  };
  await page.route("**/api/projects", (route) => route.fulfill({ json: group() }));
  await page.route("**/api/project-archive", (route) => {
    const { project_id, archived } = route.request().postDataJSON();
    const row = jobs.flatMap((item) => [item, ...(item.earlier_runs || [])]).find((item) => item.id === project_id);
    row.archived = archived;
    return route.fulfill({ json: { project_id, archived } });
  });
  await page.goto("/?preview=1#/jobs");
}

test("groups runs and shows saved cooling loads in matching columns", async ({ page }) => {
  await openJobs(page);
  await expect(page.locator(".job-jobs-table").first().locator("thead").first()).toContainText("Cooling load");
  const current = page.locator('[data-job-id="new-run"]');
  await expect(current.locator("th")).toContainText("139A Burns Road, Turramurra NSW 2074");
  await expect(current.locator("small")).toHaveText("new-run.pdf");
  await expect(current.locator(".job-load-value")).toHaveText("37.5 kW");
  await expect(page.locator('[data-job-id="old-run"]')).toBeHidden();
  await page.getByText("1 earlier run").click();
  await expect(page.locator('[data-job-id="old-run"]')).toBeVisible();
  await expect(page.locator('[data-job-id="old-run"] .job-load-value')).toHaveText("30.1 kW · out of date");
  await expect(page.locator('[data-job-id="building"] .job-load-value')).toHaveText("Building only · 12.3 kW");
  await expect(page.locator('[data-job-id="unknown"] .job-load-value')).toHaveText("—");
  await expect(page.locator('[data-job-id="unknown"] th a')).toHaveText("unknown.pdf");
});

test("a saved total of zero reads as no rooms counted", async ({ page }) => {
  await page.route("**/api/projects", (route) => route.fulfill({ json: [job("zero", "2 Main St, Ryde", 0, { cooling_load_kind: "building_only" })] }));
  await page.goto("/?preview=1#/jobs");
  await expect(page.locator('[data-job-id="zero"] .job-load-value')).toHaveText("No rooms counted yet");
});

test("archive hides a job and the archived toggle reveals it", async ({ page }) => {
  await openJobs(page);
  await page.locator('[data-job-id="building"] [data-archive-job]').click();
  await expect(page.locator('[data-job-id="building"]')).toBeHidden();
  await expect(page.getByText("Show archived (1)")).toBeVisible();
  await page.getByText("Show archived (1)").click();
  await expect(page.locator('[data-job-id="building"]')).toBeVisible();
  await page.locator('[data-job-id="building"] [data-archive-job]').click();
  await expect(page.getByText("Show archived (1)")).toHaveCount(0);
  await expect(page.locator('[data-job-id="building"]')).toBeVisible();
});

test("delete is offered only on archived jobs, asks first, and removes the job", async ({ page }) => {
  const jobs = [
    job("live", "1 Main St, Ryde", 12.34, { can_delete: true }),
    job("old", "2 Main St, Ryde", 9.5, { archived: true, can_delete: true }),
    job("shared", "3 Main St, Ryde", 8, { archived: true, can_delete: false }),
  ];
  const posts = [];
  await page.route("**/api/projects", (route) => route.fulfill({ json: jobs }));
  await page.route("**/api/job-delete", (route) => {
    const body = route.request().postDataJSON();
    posts.push(body);
    jobs.splice(jobs.findIndex((item) => item.id === body.project_id), 1);
    return route.fulfill({ json: { project_id: body.project_id, deleted: true, backups_kept: ["output/backups/old-1"] } });
  });
  await page.goto("/?preview=1#/jobs");
  await expect(page.locator('[data-job-id="live"] [data-delete-job]')).toHaveCount(0);
  await page.getByText("Show archived (2)").click();
  await expect(page.locator('[data-job-id="shared"] [data-delete-job]')).toHaveCount(0);
  const remove = page.locator('[data-job-id="old"] [data-delete-job]');
  page.once("dialog", (dialog) => dialog.dismiss());
  await remove.click();
  await expect(page.locator('[data-job-id="old"]')).toHaveCount(1);
  expect(posts).toEqual([]);
  page.once("dialog", (dialog) => {
    expect(dialog.message()).toContain("2 Main St, Ryde");
    return dialog.accept();
  });
  await remove.click();
  await expect(page.locator("[data-jobs-status]")).toHaveText(
    "“2 Main St, Ryde” was deleted. 1 backup copy is kept in output/backups; remove it by hand if needed.",
  );
  await expect(page.locator('[data-job-id="old"]')).toHaveCount(0);
  expect(posts).toEqual([{ project_id: "old", confirm: "old" }]);
});

test("a refused delete says why and leaves the job", async ({ page }) => {
  await page.route("**/api/projects", (route) => route.fulfill({ json: [job("old", "2 Main St, Ryde", 9.5, { archived: true, can_delete: true })] }));
  await page.route("**/api/job-delete", (route) => route.fulfill({ status: 400, json: {
    error: "The job can't be deleted while the load calculation is running. Stop it or wait for it to finish." } }));
  await page.goto("/?preview=1#/jobs");
  await page.getByText("Show archived (1)").click();
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator('[data-job-id="old"] [data-delete-job]').click();
  await expect(page.locator("[data-jobs-status]")).toHaveText(
    "The job couldn’t be deleted: The job can't be deleted while the load calculation is running. Stop it or wait for it to finish.",
  );
  await expect(page.locator('[data-job-id="old"] [data-delete-job]')).toBeEnabled();
});

test("a load not ready for sizing is hollow and says Not ready; a ready one is plain", async ({ page }) => {
  const reason = "Windows haven't been read from the drawings yet.";
  await page.route("**/api/projects", (route) => route.fulfill({ json: [
    job("unready", "3 Main St, Ryde", 5.94, { cooling_load_ready: false, cooling_load_not_ready_reason: reason }),
    job("ready", "4 Main St, Ryde", 21.66, { cooling_load_ready: true, cooling_load_not_ready_reason: "" }),
    job("nothing", "5 Main St, Ryde", null, { cooling_load_ready: false, cooling_load_not_ready_reason: "" }),
    job("updating", "6 Main St, Ryde", 7.25, { cooling_load_ready: false, cooling_load_not_ready_reason: "" }),
  ] }));
  await page.goto("/?preview=1#/jobs");
  const unready = page.locator('[data-job-id="unready"] .job-load-value');
  await expect(unready).toHaveText("5.9 kW · Not ready");
  await expect(unready.locator(".hollow")).toHaveText("5.9 kW");
  await expect(unready).toHaveAttribute("title", reason);
  const ready = page.locator('[data-job-id="ready"] .job-load-value');
  await expect(ready).toHaveText("21.7 kW");
  await expect(ready.locator(".hollow")).toHaveCount(0);
  await expect(page.locator('[data-job-id="nothing"] .job-load-value')).toHaveText("—");
  // Still calculating: the saved figure, never drawn hollow.
  await expect(page.locator('[data-job-id="updating"] .job-load-value')).toHaveText("7.3 kW");
  await expect(page.locator('[data-job-id="updating"] .hollow')).toHaveCount(0);
});

test("a job waiting for Start says Not started and its link opens the check screen", async ({ page }) => {
  await page.route("**/api/projects", (route) => route.fulfill({ json: [
    job("waiting", "", null, { start_status: "awaiting_start", needs_you: {} }),
    job("started", "", null, { start_status: "started", needs_you: {} }),
    job("old", "", null, { needs_you: {} }),
  ] }));
  await page.goto("/?preview=1#/jobs");
  const waiting = page.locator('[data-job-id="waiting"]');
  await expect(waiting.locator("td").first()).toHaveText("Not started");
  await expect(waiting.locator("th a")).toHaveAttribute("href", "#/job/waiting/check");
  // A started job and one uploaded before the check screen (no start_status) read exactly as before.
  for (const id of ["started", "old"]) {
    const row = page.locator(`[data-job-id="${id}"]`);
    await expect(row.locator("td").first()).toHaveText("Drawings");
    await expect(row.locator("th a")).toHaveAttribute("href", `#/job/${id}/drawings`);
  }
});

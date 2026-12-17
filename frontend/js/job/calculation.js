import { getJson, sendJson } from "./api.js";

// Runs a calculation (phase "full" or "phase1_base_room") on the server and waits for it to finish. Resolves when the
// job is done; throws with a plain message otherwise. A status check that fails once or twice while the run is
// rewriting its files (the server answers those with an error) is asked again instead of ending the wait: the run
// carries on and the page must still refresh when it finishes.
const MAX_FAILED_CHECKS = 3;
export async function runCalculation(projectId, phase, reviewer, onWait = () => {}) {
  let job = await sendJson("/api/job-calculation", { project_id: projectId, phase, reviewer });
  // The server hands back a run already going instead of starting one (job_runner): it read the inputs as they were.
  // A building load that is already current is also answered "deduplicated", with status done (calculation_service.
  // start): nothing is running then, so only a reused run still queued or running counts.
  const deduplicated = Boolean(job.deduplicated) && ["queued", "running"].includes(job.status);
  // That run's own phase: polling can later see another run (a finished full run hands off to an automatic building
  // load refresh, job_runner maybe_start_phase1), so keep the one the server first answered with.
  const reusedPhase = deduplicated ? job.phase : undefined;
  const started = Date.now();
  let failedChecks = 0;
  while (["queued", "running"].includes(job.status)) {
    if (Date.now() - started > 600000) throw new Error("The update is still running. Come back to the job to see it finish.");
    onWait();
    await new Promise((resolve) => setTimeout(resolve, 2000));
    try {
      job = await getJson(`/api/job-calculation?project_id=${encodeURIComponent(projectId)}`);
      failedChecks = 0;
    } catch (error) {
      if (++failedChecks >= MAX_FAILED_CHECKS) throw error;
    }
  }
  if (job.status !== "done") throw new Error(job.error || "The load didn't update.");
  return { ...job, deduplicated, reusedPhase };
}

// A finished calculation's worker is still saving the view the pages read for a few seconds, and until it has, the
// summary answers the old figures with view_updating: true (backend/calculation_service.view_updating). Every path that
// starts a calculation waits here before it refreshes, so the page it redraws shows the new figures.
export const STILL_SAVING = "Archie is still saving the new figures. Refresh the page in a moment.";
export const FRESH_WAIT = { tries: 20, ms: 2000 };
export async function waitForFreshView(projectId) {
  for (let attempt = 0; attempt <= FRESH_WAIT.tries; attempt++) {
    let summary = null;
    try {
      summary = await getJson(`/api/job-summary?project_id=${encodeURIComponent(projectId)}`);
    } catch {
      // A failed check says nothing about the figures: not known yet, so ask again (it counts toward the limit).
    }
    // The summary itself (truthy), so a caller can also see whether the load is out of date again.
    if (summary && !summary.view_updating) return summary;
    if (attempt < FRESH_WAIT.tries) await new Promise((resolve) => setTimeout(resolve, FRESH_WAIT.ms));
  }
  return false;
}

// runCalculation, then wait for the fresh view. Resolves the fresh summary (truthy) when the new figures are readable, false when the wait ran out.
export async function runCalculationAndWait(projectId, phase, reviewer, onWait) {
  await runCalculation(projectId, phase, reviewer, onWait);
  return waitForFreshView(projectId);
}

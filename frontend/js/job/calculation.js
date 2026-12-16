import { getJson, sendJson } from "./api.js";

// Runs a calculation (phase "full" or "phase1_base_room") on the server and waits for it to finish. Resolves when the
// job is done; throws with a plain message otherwise. A status check that fails once or twice while the run is
// rewriting its files (the server answers those with an error) is asked again instead of ending the wait: the run
// carries on and the page must still refresh when it finishes.
const MAX_FAILED_CHECKS = 3;
export async function runCalculation(projectId, phase, reviewer, onWait = () => {}) {
  let job = await sendJson("/api/job-calculation", { project_id: projectId, phase, reviewer });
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
  return job;
}

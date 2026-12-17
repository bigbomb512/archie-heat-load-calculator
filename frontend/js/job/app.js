import { getJson, route, navigate, escapeHtml } from "./api.js";
import { renderFrame } from "./frame.js";
import { renderDrawings } from "./drawings.js";
import { renderDesk } from "./desk.js";
import { renderOperating } from "./operating.js";
import { renderResults } from "./results.js";
import { renderJobs, renderNewJob } from "./jobs.js";
import { renderJobDetails } from "./editors.js";
import { renderFix } from "./fix.js";
import { renderCheck } from "./check.js";
import { renderSystem } from "./system.js";
import { loadJobSummary } from "./summary.js";

// Every module above loaded: the boot fallback in index.html stands down.
window.archieStarted = true;

const root = document.querySelector("#jobApp");
let generation = 0;
let shownHash = null;
// The last status each job's screens returned: the frame drawn while the next screen loads uses it, so the header and
// steps stay put instead of a blank "Loading" page (results took 6 s and the design step 15 s, 2026-11-24).
const lastStatus = new Map();
const LOADING = `<section class="job-panel job-loading" aria-busy="true"><p role="status">Loading this step…</p>
  <div class="job-skeleton" aria-hidden="true"><i></i><i></i><i></i></div></section>`;
async function render() {
  const current = ++generation;
  root.hidden = false;
  // A redraw of the screen already showing (a step finished) keeps it until the new one is ready.
  if (location.hash !== shownHash) {
    // Another step of the same job keeps its header until the new step's frame is drawn (below).
    const jobOf = (hash) => (hash || "").split("/").slice(0, 3).join("/");
    const main = root.querySelector("main");
    if (location.hash.startsWith("#/job/") && jobOf(location.hash) === jobOf(shownHash) && main && root.querySelector(".job-header")) {
      main.setAttribute("data-loading", "screen");
      main.setAttribute("aria-busy", "true");
    } else {
      root.innerHTML = `<main class="job-main" data-loading="screen"><p role="status">Loading the job…</p></main>`;
    }
  }
  shownHash = location.hash;
  try {
    const routeState = route();
    if (routeState.step === "jobs") {
      const page = await renderJobs();
      if (current !== generation) return;
      root.innerHTML = page.content;
      page.bind?.();
      return;
    }
    if (routeState.step === "new-job") {
      const page = renderNewJob();
      root.innerHTML = page.content;
      page.bind?.();
      return;
    }
    const projects = await getJson("/api/projects");
    if (current !== generation) return;
    let projectId = routeState.projectId;
    if (!projectId && routeState.step !== "jobs") {
      const first = projects[0];
      if (first) {
        navigate(first.id, "drawings");
        return;
      }
    }
    if (!projectId) {
      root.innerHTML = `<main class="job-main"><h1>Jobs</h1><p>Choose a job to continue.</p>${projects.map((project) => `<p><a href="#/job/${encodeURIComponent(project.id)}/drawings">${escapeHtml(project.name)}</a></p>`).join("")}</main>`;
      return;
    }
    const listed = projects.flatMap((item) => [item, ...(item.earlier_runs || [])]).find((item) => String(item.id) === projectId);
    const project = listed || { id: projectId, name: "Job" };
    let step = routeState.step || "drawings";
    // A new upload waits on the check screen until Start; a job uploaded before the check screen never shows it.
    if (project.start_status === "awaiting_start" && step !== "check") {
      navigate(projectId, "check");
      return;
    }
    // A job the list doesn't know yet is left to the check screen: /api/job-check says "started" for an older job.
    if (step === "check" && listed && project.start_status !== "awaiting_start") {
      navigate(projectId, "drawings");
      return;
    }
    // Old review routes keep their screens in the three-stage frame.
    if (step === "house") step = "rooms";
    if (step === "system" && !project.results_ready) {
      navigate(projectId, project.phase2_complete ? "results" : "rooms");
      return;
    }
    if (step === "operating" && !project.phase1_complete) {
      navigate(projectId, "rooms");
      return;
    }
    if (step === "results" && !project.results_ready) {
      navigate(projectId, project.phase2_complete ? "operating" : "operating");
      return;
    }
    if (root.querySelector('main[data-loading="screen"]') || !root.querySelector(".job-header")) {
      // Drawn at once from what the jobs list knows; the screen replaces it when ready.
      const known = lastStatus.get(projectId) || { name: project.display_name || project.name, phase1_complete: project.phase1_complete,
        phase2_complete: project.phase2_complete, results_ready: project.results_ready, stage: project.stage,
        ...(project.start_status ? { start_status: project.start_status } : {}) };
      root.innerHTML = renderFrame({ project, projectId, step, status: known,
        content: LOADING, statusLine: "Loading this step…" }).replace('id="main"', 'id="main" data-loading="screen"');
    }
    const screen =
      step === "check"
        ? await renderCheck(projectId, project)
        : step === "rooms"
        ? await renderDesk(project, projectId, routeState.roomId)
        : step === "operating"
          ? await renderOperating(projectId)
          : step === "results"
            ? await renderResults(projectId)
            : step === "details"
              ? await renderJobDetails(projectId)
              : step === "fix"
                ? await renderFix(projectId)
                : step === "system"
                  ? await renderSystem(projectId)
                  : await renderDrawings(project, projectId);
    if (current !== generation) return;
    if (screen.status) lastStatus.set(projectId, screen.status);
    root.innerHTML = renderFrame({
      project,
      projectId,
      step,
      status: screen.status,
      content: screen.content,
      statusLine: screen.statusLine,
    });
    screen.bind?.();
    // Before Start there is no load and nothing to check: the check screen has no summary strip.
    if (step !== "check") loadJobSummary(projectId, () => current === generation);
  } catch (error) {
    if (current !== generation) return;
    root.innerHTML = `<main class="job-main"><section class="job-error" role="alert"><h1>Could not load this job</h1><p>${escapeHtml(error.message)}</p><a href="#/jobs">Jobs</a></section></main>`;
  }
}
// The skip link moves focus to the step without touching the URL: the app routes by the hash, so "#main" would be
// read as a page (found by keyboard test, 2026-11-24).
document.addEventListener("click", (event) => {
  const skip = event.target.closest?.(".job-skip");
  if (!skip) return;
  event.preventDefault();
  const main = document.getElementById("main");
  main?.focus();
  main?.scrollIntoView({ block: "start" });
});
window.addEventListener("hashchange", render);
window.addEventListener("popstate", render);
render();

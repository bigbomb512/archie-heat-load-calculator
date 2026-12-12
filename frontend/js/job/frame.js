import { escapeHtml } from "./api.js";

const STAGES = [["read", "drawings", "Read"], ["review", "rooms", "Review"], ["report", "results", "Report"]];
export function stageForStep(step) {
  if (["house", "rooms", "operating", "fix", "phase1", "phase2"].includes(step)) return "review";
  if (["results", "system"].includes(step)) return "report";
  return step === "details" ? "details" : "read";
}

export function renderFrame({ project, projectId, step, status, content, statusLine, actionLabel }) {
  const params = new URLSearchParams(location.search);
  const active = stageForStep(step);
  const done = {
    read: Boolean(status?.drawings_confirmed || status?.phase1_complete || (status?.stage && status.stage !== "drawings")),
    review: Boolean(status?.phase1_complete && status?.phase2_complete),
    report: Boolean(status?.results_ready && !status?.result_stale),
  };
  const id = encodeURIComponent(projectId);
  const tools = params.has("engineer") || params.has("operator")
    ? `<details class="job-tools-menu"><summary aria-label="More tools">⋯</summary><div><a href="/?engineer=1#/job/${id}/drawings">Detailed tools</a><a href="/?operator=1#/job/${id}/drawings">Manual AI task review</a></div></details>` : "";
  const header = `<a class="job-skip" href="#main">Skip to the step</a><header class="job-header"><div class="job-head-inner">
    <a href="#/jobs" aria-label="Jobs"><img class="job-wordmark" src="/frontend/assets/images/archie-wordmark.svg" alt="Archie"></a>
    <nav class="job-crumbs" aria-label="Where you are"><a href="#/jobs">Jobs</a><span aria-hidden="true">/</span>
      <div class="job-name"><strong>${escapeHtml(status?.name || project?.display_name || project?.name || "Job")}</strong> <span>${escapeHtml(project?.site || project?.address || status?.address || status?.found_site || "Site not added yet")}</span></div>
    </nav>
    <a class="job-details" href="#/job/${id}/details">Job details</a>${tools}
    <nav class="job-steps" aria-label="Job stages">${STAGES.map(([key, target, label]) => `<a class="job-step ${done[key] ? "done" : ""} ${key === active ? "current" : ""}" data-stage="${key}" href="#/job/${id}/${target}"${key === active ? ' aria-current="step"' : ""}><span class="job-stage-dot" aria-hidden="true">${done[key] && key !== active ? "✓" : ""}</span><span>${label}</span></a>`).join("")}</nav>
    <button type="button" class="job-button secondary job-export" data-job-export disabled title="The report is available once the load is ready for sizing.">Export</button>
  </div></header>`;
  const statusBlock = statusLine === null && !actionLabel ? "" : `<div class="job-status-row"><p class="job-status" role="status">${escapeHtml(statusLine || "Reviewing the drawing set. You can close this page and return later.")}</p>${actionLabel ? `<button class="job-button" id="jobPrimaryAction">${escapeHtml(actionLabel)}</button>` : ""}</div>`;
  const title = step === "details" ? "Job details" : STAGES.find(([key]) => key === active)?.[2] || "Job";
  const heading = /<h1[\s>]/.test(content) ? "" : `<h1 class="job-sr-only">${escapeHtml(title)}</h1>`;
  return `${header}<main class="job-main" id="main" tabindex="-1" data-step="${escapeHtml(step)}" data-stage="${active}">${heading}<section class="job-summary" data-job-summary aria-label="The answer so far" hidden></section><div data-todo-slot></div>${statusBlock}${content}</main>`;
}

export function updateFrameSummary(summary, projectId) {
  const answer = summary.answer || {};
  const ready = answer.ready_for_sizing === true;
  const control = document.querySelector("[data-job-export]");
  if (control) {
    control.disabled = !ready;
    control.title = ready ? "Open the Report stage" : answer.not_ready_reason || answer.note || "The report is available once the load is ready for sizing.";
    control.onclick = ready ? () => {
      // On the Report stage the sheet is the export: print it (Save as PDF). Elsewhere, go to the Report stage.
      if (document.querySelector("[data-report-sheet]")) window.print();
      else location.hash = `#/job/${encodeURIComponent(projectId)}/results`;
    } : null;
  }
  const problems = { read: false, review: false, report: false };
  // An amber dot: something to check there. Red: something there keeps a room out of the total or blocks the load.
  const blocks = { read: false, review: false, report: false };
  for (const todo of summary.todos || []) {
    const stage = stageForStep(todo.step || "rooms");
    problems[stage === "details" ? "review" : stage] = true;
    if (todo.severity === "blocks") blocks[stage === "details" ? "review" : stage] = true;
  }
  document.querySelectorAll(".job-step[data-stage]").forEach(stage => {
    const problem = problems[stage.dataset.stage];
    stage.classList.toggle("problem", problem);
    stage.classList.toggle("blocks", Boolean(blocks[stage.dataset.stage]));
    const dot = stage.querySelector(".job-stage-dot");
    if (dot) dot.textContent = !problem && stage.classList.contains("done") && !stage.classList.contains("current") ? "✓" : "";
  });
}

export function bindFrameAction(projectId, step, handler) {
  document.querySelector("#jobPrimaryAction")?.addEventListener("click", () => handler?.(projectId, step));
}

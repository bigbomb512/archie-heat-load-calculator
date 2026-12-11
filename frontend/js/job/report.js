import { escapeHtml, fmt } from "./api.js";

const number = value => typeof value === "number" && Number.isFinite(value);
const saved = (value, missing = "—") => number(value) ? fmt(value) : missing;

// Both Report routes use only the values their existing requests have already loaded.
export function reportSheet(data, answer = {}) {
  const project = data.project || {};
  const name = project.name || "Job";
  const ready = answer.ready_for_sizing === true;
  const reason = answer.not_ready_reason || answer.note || "The load has not been confirmed as ready for sizing.";
  const suggestion = answer.suggested_system || data.suggested;
  const conditions = (data.conditions || []).filter(([, value]) => value != null && value !== "");
  const pages = (data.pages || []).map(page => [page.drawing_number, page.title,
    page.page != null ? `(page ${page.page})` : ""].filter(Boolean).join(" ")).filter(Boolean);
  const today = new Date();
  const date = new Intl.DateTimeFormat("en-AU", { day: "numeric", month: "long", year: "numeric" }).format(today);
  return `<article class="job-report-sheet" data-report-sheet aria-label="Cooling load report">
    ${ready ? "" : '<div class="job-report-stamp" data-report-stamp>Draft: not for sizing</div>'}
    <header class="job-report-heading"><strong>Archie</strong><span>Cooling load report</span></header>
    <h2 class="job-report-title">Cooling load for ${escapeHtml(name)}</h2>
    ${ready ? "" : `<p class="job-report-reason" data-report-reason>${escapeHtml(reason)}</p>`}
    ${project.address ? `<p class="job-report-site">${escapeHtml(project.address)}</p>` : ""}
    <section class="job-report-answer" aria-label="Whole-house cooling load">
      <div><span class="job-caption">Whole-house cooling load</span><strong data-report-total>${number(data.total) ? `${fmt(data.total)} kW` : "Not calculated"}</strong></div>
      ${suggestion ? `<p>Suggested system: ${escapeHtml(suggestion)}</p>` : ""}
    </section>
    <h2>Room by room</h2>
    <table class="job-report-rooms" data-report-rooms><caption class="job-sr-only">Saved cooling load by room</caption>
      <thead><tr><th scope="col">Room</th><th scope="col">Area m²</th><th scope="col">${escapeHtml(data.kwLabel || "Peak kW")}</th><th scope="col">W/m²</th></tr></thead>
      <tbody>${(data.rooms || []).map(room => `<tr><th scope="row">${escapeHtml(room.name)}</th><td>${saved(room.area)}</td><td>${saved(room.kw, "Not calculated")}</td><td>${saved(room.w_m2)}</td></tr>`).join("") || '<tr><td colspan="4">No saved room loads.</td></tr>'}</tbody>
    </table>
    ${conditions.length ? `<section><h2>Design conditions</h2><dl class="job-report-conditions">${conditions.map(([label, value]) => `<dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd>`).join("")}</dl></section>` : ""}
    ${pages.length ? `<section><h2>What this is based on</h2><ul class="job-report-drawings">${pages.map(page => `<li>${escapeHtml(page)}</li>`).join("")}</ul></section>` : ""}
    <footer><span>Prepared by Archie for ${escapeHtml(name)}</span><time datetime="${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}">${escapeHtml(date)}</time></footer>
  </article>`;
}

let summaryListener, errorListener;
export function bindReportSheet(data) {
  if (summaryListener) window.removeEventListener("archie:summary", summaryListener);
  if (errorListener) window.removeEventListener("archie:summary-error", errorListener);
  let sheet = document.querySelector("[data-report-sheet]");
  summaryListener = event => {
    if (!sheet?.isConnected) {
      window.removeEventListener("archie:summary", summaryListener);
      window.removeEventListener("archie:summary-error", errorListener);
      return;
    }
    const answer = event.detail?.answer || {};
    sheet.outerHTML = reportSheet(data, answer);
    sheet = document.querySelector("[data-report-sheet]");
    const control = document.querySelector("[data-job-export]");
    // frame.js alone owns the enabled rule and click handler.
    if (control) control.textContent = answer.ready_for_sizing === true ? "Export" : "Export a draft";
  };
  window.addEventListener("archie:summary", summaryListener);
  // A summary that fails to load leaves readiness unknown: the sheet goes back to a draft.
  errorListener = event => summaryListener?.({ detail: { answer: { ready_for_sizing: false,
    not_ready_reason: `Readiness couldn't be checked: ${event.detail}` } } });
  window.addEventListener("archie:summary-error", errorListener);
}

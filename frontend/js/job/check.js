import { getJson, sendJson, navigate, escapeHtml, route } from "./api.js";
import { usualRead } from "./read-steps.js";

// The check screen between upload and reading: the pages Archie found (click one to skip it), an optional typed site
// address, and the Start button. Nothing goes to the AI until Start.
const POLL_MS = 1500;
// More pages than this that Archie won't read fold under "Other pages (N)".
const FOLD_OVER = 4;
// Polls in a row that may fail (a missed refresh) before the screen stops and says why.
const POLL_TRIES = 3;
// The server's shortest site address (ai/site_location_resolution.validate_site_location_resolution).
const ADDRESS_MIN = 5;

const checkUrl = (projectId) => `/api/job-check?project_id=${encodeURIComponent(projectId)}`;
const capital = (text) => String(text || "").charAt(0).toUpperCase() + String(text || "").slice(1);

function lede(data) {
  const count = Number(data.page_count) || (data.pages || []).length;
  const found = count ? `${count} ${count === 1 ? "page" : "pages"} found. ` : "";
  return `<p class="job-check-lede">${found}<b>Nothing has been sent to the AI yet.</b></p>`;
}

function purposeLine(row, read) {
  return `Page ${Number(row.page)} · ${read ? escapeHtml(capital(row.purpose)) : "Skipped"}`;
}

function cardMarkup(row) {
  const page = Number(row.page);
  const thumb = row.thumbnail ? `<img src="${escapeHtml(row.thumbnail)}" alt="" loading="lazy">` : "";
  return `<button type="button" class="job-check-card ${row.read ? "" : "skipped"}" data-check-page="${page}" aria-pressed="${row.read ? "true" : "false"}">
    <span class="job-check-thumb" data-page-number="Page ${page}">${thumb}</span>
    <span class="job-check-tick" aria-hidden="true">✓</span>
    <span class="job-check-meta"><strong>${escapeHtml(row.label || `Page ${page}`)}</strong><span data-check-purpose>${purposeLine(row, row.read)}</span></span>
  </button>`;
}

function countLine(read, total) {
  return `${read} of ${total} · click a page to skip it`;
}

function readyMarkup(data) {
  const pages = data.pages || [];
  const reading = pages.filter((row) => row.read);
  const others = pages.filter((row) => !row.read);
  const fold = others.length > FOLD_OVER;
  const grid = (rows) => `<div class="job-check-grid">${rows.map(cardMarkup).join("")}</div>`;
  return `<div class="job-check-columns">
    <section class="job-check-pages" aria-labelledby="check-pages-title">
      <h2 class="job-check-section" id="check-pages-title">Pages Archie will read <span data-check-count>${countLine(reading.length, pages.length)}</span></h2>
      ${grid(fold ? reading : [...reading, ...others])}
      ${fold ? `<details class="job-check-other" data-check-other><summary>Other pages (${others.length})</summary>${grid(others)}</details>` : ""}
    </section>
    <aside class="job-check-panel" aria-label="Start reading">
      <fieldset class="job-check-address">
        <legend>Site address</legend>
        <label class="job-check-option"><input type="radio" name="check-site" value="find" checked><span>Let Archie find it on the drawings<small>You confirm it later</small></span></label>
        <label class="job-check-option"><input type="radio" name="check-site" value="type"><span>Type it in</span></label>
        <input class="job-check-input" type="text" data-check-address aria-label="Site address" placeholder="e.g. 12 Smith St, Pennant Hills NSW" autocomplete="street-address" hidden>
      </fieldset>
      <button type="button" class="job-button job-check-start" data-check-start>Start reading</button>
      <p class="job-check-error" data-check-error role="alert"></p>
      <p class="job-check-hint">Usually ${escapeHtml(usualRead(data.usual_minutes))}. You can close this page; Archie keeps going.</p>
    </aside>
  </div>`;
}

function bodyMarkup(data) {
  const head = `<h1>Check the drawings before Archie starts</h1>${lede(data)}`;
  if (data.state === "failed") {
    return `${head}<div class="job-check-stopped"><p class="job-check-error" data-check-error role="alert">${escapeHtml(data.error || "Reading the PDF stopped.")}</p>
      <button type="button" class="job-button" data-check-retry>Read the PDF again</button></div>`;
  }
  if (data.state !== "ready") return `${head}<p class="job-check-wait" data-check-reading role="status">Reading the PDF…</p>`;
  return `${head}${readyMarkup(data)}`;
}

function frameStatus(project) {
  return { name: project.display_name || project.name, address: project.address || "", found_site: project.found_site || "",
    stage: project.stage, drawings_confirmed: project.drawings_confirmed, phase1_complete: project.phase1_complete,
    phase2_complete: project.phase2_complete, results_ready: project.results_ready, result_stale: project.result_stale,
    start_status: project.start_status || "awaiting_start" };
}

// Still on this job's check screen (the user may have moved on while a poll or a Start was in flight). The route is
// compared as the router reads it, so "#/job/<id>/check/" counts too.
function stillHere(root, projectId) {
  const here = route();
  return root.isConnected && here.projectId === projectId && here.step === "check";
}

function bindReady(root, projectId, data) {
  const chosen = new Set((data.pages || []).filter((row) => row.read).map((row) => Number(row.page)));
  const total = (data.pages || []).length;
  const byPage = new Map((data.pages || []).map((row) => [Number(row.page), row]));
  const count = root.querySelector("[data-check-count]");
  root.querySelectorAll(".job-check-thumb img").forEach((img) => img.addEventListener("error", () => { img.hidden = true; }));
  root.querySelectorAll("[data-check-page]").forEach((card) => card.addEventListener("click", () => {
    const page = Number(card.dataset.checkPage);
    const read = !chosen.has(page);
    if (read) chosen.add(page); else chosen.delete(page);
    card.classList.toggle("skipped", !read);
    card.setAttribute("aria-pressed", read ? "true" : "false");
    card.querySelector("[data-check-purpose]").innerHTML = purposeLine(byPage.get(page), read);
    count.textContent = countLine(chosen.size, total);
  }));
  const address = root.querySelector("[data-check-address]");
  root.querySelectorAll('input[name="check-site"]').forEach((radio) => radio.addEventListener("change", () => {
    address.hidden = root.querySelector('input[name="check-site"]:checked')?.value !== "type";
    if (!address.hidden) address.focus();
  }));
  const start = root.querySelector("[data-check-start]");
  const error = root.querySelector("[data-check-error]");
  let sending = false;
  start.addEventListener("click", async () => {
    if (sending) return;
    const typing = root.querySelector('input[name="check-site"]:checked')?.value === "type";
    const typed = typing ? address.value.trim() : "";
    if (typing && typed.length < ADDRESS_MIN) {
      error.textContent = "Type the site address, or let Archie find it.";
      address.focus();
      return;
    }
    sending = true;
    start.disabled = true;
    error.textContent = "";
    try {
      const reply = await sendJson("/api/job-start", { project_id: projectId, pages: [...chosen].sort((a, b) => a - b),
        site_address: typed || null });
      if (!stillHere(root, projectId)) return;
      if (reply.state === "started") {
        navigate(projectId, "drawings");
        return;
      }
      show(root, projectId, reply);
    } catch (problem) {
      if (!stillHere(root, projectId)) return;
      error.textContent = problem.message;
      sending = false;
      start.disabled = false;
    }
  });
}

function pollStopped(root, data, message) {
  root.innerHTML = `<h1>Check the drawings before Archie starts</h1>${lede(data)}<div class="job-check-stopped">
    <p class="job-check-error" data-check-error role="alert">${escapeHtml(message || "Archie couldn't check this job.")}</p>
    <a class="job-button" href="#/jobs">Back to Jobs</a></div>`;
}

function poll(root, projectId, data = {}, failures = 0) {
  setTimeout(async () => {
    if (!stillHere(root, projectId)) return;
    let next;
    try {
      next = await getJson(checkUrl(projectId));
    } catch (problem) {
      if (!stillHere(root, projectId)) return;
      // A missed refresh: try again on the next tick, but not for ever (the job was deleted, or access ended).
      if (failures + 1 >= POLL_TRIES) pollStopped(root, data, problem.message);
      else poll(root, projectId, data, failures + 1);
      return;
    }
    if (!stillHere(root, projectId)) return;
    if (next.state === "reading") poll(root, projectId, next);
    else show(root, projectId, next);
  }, POLL_MS);
}

function show(root, projectId, data) {
  if (data.state === "started") {
    navigate(projectId, "drawings");
    return;
  }
  root.innerHTML = bodyMarkup(data);
  bind(root, projectId, data);
}

function bind(root, projectId, data) {
  if (data.state === "ready") bindReady(root, projectId, data);
  else if (data.state === "failed") {
    const retry = root.querySelector("[data-check-retry]");
    retry.addEventListener("click", async () => {
      retry.disabled = true;
      try {
        await sendJson("/api/new-job", { project_id: projectId, action: "retry" });
        if (!stillHere(root, projectId)) return;
        show(root, projectId, { ...data, state: "reading", error: "" });
      } catch (problem) {
        if (!stillHere(root, projectId)) return;
        root.querySelector("[data-check-error]").textContent = problem.message;
        retry.disabled = false;
      }
    });
  } else poll(root, projectId, data);
}

export async function renderCheck(projectId, project = {}) {
  const data = await getJson(checkUrl(projectId));
  const status = frameStatus(project);
  if (data.state === "started") {
    // Started in another tab since the jobs list was read: the Read page is next.
    return { content: "", status, statusLine: null, bind: () => navigate(projectId, "drawings") };
  }
  return {
    content: `<div class="job-check" data-check>${bodyMarkup(data)}</div>`,
    status,
    statusLine: null,
    bind: () => bind(document.querySelector("[data-check]"), projectId, data),
  };
}

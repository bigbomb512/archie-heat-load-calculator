import { getJson, sendJson, escapeHtml, fmt, navigate } from "./api.js";
import { runCalculation, waitForFreshView, STILL_SAVING } from "./calculation.js";

// Quick fixes: correct what the drawings got wrong (a room's name, use, area, people, cooled or not; its windows'
// glass, blinds and shade) and update the load, without reading the drawings again (backend/quick_fix_service.py).

const query = (projectId) => `?project_id=${encodeURIComponent(projectId)}`;

function number(value, digits = 1) {
  return value == null || value === "" || !Number.isFinite(Number(value))
    ? ""
    : String(Number(Number(value).toFixed(digits)));
}

// A room the plan can't count until it is answered (job_plan_service._room_state): it leads the table.
const NEEDS = { needs_use: "Needs a use", needs_area: "Needs an area" };

function roomRow(room, uses) {
  const id = escapeHtml(room.room_id);
  const renamed = room.name !== room.label;
  const useOptions = Object.entries(uses)
    .filter(([key]) => key !== "not_a_room")
    .map(
      ([key, label]) =>
        `<option value="${escapeHtml(key)}" ${room.use_id === key ? "selected" : ""}>${escapeHtml(label)}</option>`,
    )
    .join("");
  const cooled = room.can_cool
    ? `<input type="checkbox" data-field="cooled" ${room.cooled ? "checked" : ""} aria-label="${escapeHtml(room.name)} is cooled">`
    : `<span class="job-muted" title="Change its use to cool it">Not by its use</span>`;
  return `<tr data-room="${id}">
    <th scope="row"><input class="job-fix-name" data-field="name" value="${escapeHtml(room.name)}" maxlength="80" aria-label="Name of ${escapeHtml(room.label)}">
      ${renamed ? `<small class="job-row-source">On the drawings: ${escapeHtml(room.label)}</small>` : ""}
      ${room.level ? `<small class="job-row-source">${escapeHtml(room.level)}</small>` : ""}
      ${NEEDS[room.state] ? `<small class="job-fix-needs">${NEEDS[room.state]}</small>` : ""}</th>
    <td><select data-field="use" aria-label="Use of ${escapeHtml(room.name)}"><option value="">${room.use_id ? "" : "Choose a use"}</option>${useOptions}</select></td>
    <td><input class="job-fix-number" data-field="area_m2" type="number" min="0.5" max="20000" step="0.1" inputmode="decimal" value="${number(room.area_m2)}" aria-label="Area of ${escapeHtml(room.name)} in m²">
      ${room.area_label ? `<small class="job-row-source">${escapeHtml(room.area_label)}</small>` : ""}</td>
    <td><input class="job-fix-number" data-field="people" type="number" min="0" max="5000" step="1" inputmode="numeric" value="${number(room.people, 0)}" placeholder="—" aria-label="People in ${escapeHtml(room.name)}"></td>
    <td class="job-fix-check">${cooled}</td>
  </tr>`;
}

function glassControl(current, presets, label) {
  const answer = current || {};
  const preset = presets.find(
    (row) => answer.u_value_w_m2k === row.u_value_w_m2k && answer.shgc === row.shgc,
  );
  const value = !current ? "drawings" : preset ? preset.id : "other";
  return `<div class="job-fix-glass">
    <select data-field="glass" aria-label="Glass in ${escapeHtml(label)}">
      <option value="drawings" ${value === "drawings" ? "selected" : ""}>As the drawings give</option>
      ${presets.map((row) => `<option value="${escapeHtml(row.id)}" ${value === row.id ? "selected" : ""}>${escapeHtml(row.label)}: U ${row.u_value_w_m2k}, SHGC ${row.shgc}</option>`).join("")}
      <option value="other" ${value === "other" ? "selected" : ""}>Other: type the U-value and SHGC</option>
    </select>
    <div class="job-fix-other" ${value === "other" ? "" : "hidden"}>
      <input class="job-fix-number" data-field="glass_u" type="number" min="0.5" max="7" step="0.1" value="${value === "other" ? number(answer.u_value_w_m2k, 2) : ""}" placeholder="U" aria-label="Glass U-value in ${escapeHtml(label)}, W/m²K">
      <input class="job-fix-number" data-field="glass_shgc" type="number" min="0.05" max="0.95" step="0.01" value="${value === "other" ? number(answer.shgc, 2) : ""}" placeholder="SHGC" aria-label="Glass SHGC in ${escapeHtml(label)}">
      <input data-field="glass_source" value="${value === "other" ? escapeHtml(answer.source || "") : ""}" placeholder="From (window schedule, certificate…)" aria-label="Where the glass values for ${escapeHtml(label)} come from">
    </div>
  </div>`;
}

function shadeControl(current, kinds, label) {
  // current: undefined (no answer: as the drawings give), null (answered: no shade) or {kind, depth_m, gap_m}.
  const shade = current || null;
  return `<div class="job-fix-shade">
    <select data-field="shade_kind" aria-label="Shade over the windows of ${escapeHtml(label)}">
      <option value="" ${current === undefined ? "selected" : ""}>As the drawings give</option>
      <option value="none" ${current === null ? "selected" : ""}>No shade</option>
      ${kinds.map((kind) => `<option value="${escapeHtml(kind)}" ${shade?.kind === kind ? "selected" : ""}>${escapeHtml(kind[0].toUpperCase() + kind.slice(1))}</option>`).join("")}
    </select>
    <span class="job-fix-other" ${shade ? "" : "hidden"}>
      <input class="job-fix-number" data-field="shade_depth" type="number" min="0.1" max="10" step="0.05" value="${shade ? number(shade.depth_m, 2) : ""}" placeholder="Depth m" aria-label="Shade depth in metres, ${escapeHtml(label)}">
      <input class="job-fix-number" data-field="shade_gap" type="number" min="0" max="5" step="0.05" value="${shade?.gap_m != null ? number(shade.gap_m, 2) : ""}" placeholder="Gap m" aria-label="Gap from the top of the glass to the shade in metres, ${escapeHtml(label)}">
    </span>
  </div>`;
}

function windowRow(target, label, summary, fix, data) {
  const blinds = data.blinds
    .map((row) => `<option value="${escapeHtml(row.id)}" ${fix.blinds === row.id ? "selected" : ""}>${escapeHtml(row.label)}</option>`)
    .join("");
  const now = summary
    ? `<small class="job-row-source">${summary.count} window${summary.count === 1 ? "" : "s"}, ${fmt(summary.area_m2)} m²; now ${escapeHtml(summary.glass.join("; ") || "no glass recorded")}${summary.blinds.length ? `; ${escapeHtml(summary.blinds.join("; "))}` : ""}${summary.shade.length ? `; ${escapeHtml(summary.shade.join("; "))}` : ""}</small>`
    : `<small class="job-row-source">Used for every room without its own answer.</small>`;
  return `<tr data-window="${escapeHtml(target)}">
    <th scope="row">${escapeHtml(label)}${now}</th>
    <td>${glassControl(fix.glass, data.glass_presets, label)}</td>
    <td><select data-field="blinds" aria-label="Inside blinds in ${escapeHtml(label)}"><option value="" ${fix.blinds ? "" : "selected"}>As the drawings give</option>${blinds}</select></td>
    <td>${shadeControl(fix.shade, data.shade_kinds, label)}</td>
  </tr>`;
}

function content(data, projectId) {
  const needy = data.rooms.filter((room) => NEEDS[room.state]);
  const others = data.rooms.filter((room) => !NEEDS[room.state]);
  const rows = (list) => list.map((room) => roomRow(room, data.uses)).join("");
  const head = `<thead><tr><th scope="col">Room</th><th scope="col">Use</th><th scope="col">Area m²</th><th scope="col">People</th><th scope="col">Cooled</th></tr></thead>`;
  // With rooms to answer, the rest fold away (closed); every row stays in the form, so Save sends folded changes too.
  const roomTables = !needy.length
    ? `<div class="job-table-wrap"><table class="job-fix-table">${head}<tbody>${rows(others) || `<tr><td colspan="5">No rooms yet.</td></tr>`}</tbody></table></div>`
    : `<div class="job-table-wrap"><table class="job-fix-table">${head}<tbody>${rows(needy)}</tbody></table></div>
       ${others.length ? `<details class="job-fix-other" data-fix-other-rooms><summary>Other rooms (${others.length})</summary>
         <div class="job-table-wrap"><table class="job-fix-table">${head}<tbody>${rows(others)}</tbody></table></div></details>` : ""}`;
  const windowRooms = data.rooms.filter((room) => room.windows.count > 0);
  const windows = [
    windowRow("*", "Every window", null, data.every_window || {}, data),
    ...windowRooms.map((room) => windowRow(room.label, room.name, room.windows, room.window_fix || {}, data)),
  ].join("");
  return `<p class="job-back-desk"><a href="#/job/${encodeURIComponent(projectId)}/rooms">Back to the desk</a></p><section class="job-panel" aria-labelledby="fix-title">
      <h1 id="fix-title">Fix rooms and windows</h1>
    </section>
    <form id="job-fix-form" novalidate>
      <section class="job-panel" aria-labelledby="fix-rooms-title">
        <h2 id="fix-rooms-title">Rooms</h2>
        ${roomTables}
      </section>
      <section class="job-panel" aria-labelledby="fix-windows-title">
        <h2 id="fix-windows-title">Windows</h2>
        <p class="job-caption">Glass, inside blinds and an awning, verandah or eave over a room's windows. A room's answer applies to all its windows. Inside blinds and curtains are recorded but not counted in the load: it is worked out as if they are open.</p>
        <div class="job-table-wrap"><table class="job-fix-table">
          <thead><tr><th scope="col">Where</th><th scope="col">Glass</th><th scope="col">Inside blinds</th><th scope="col">Shade over the windows</th></tr></thead>
          <tbody>${windows}</tbody>
        </table></div>
      </section>
      <div class="job-fix-actions">
        <button class="job-button" type="submit" id="job-fix-save">Save and update the load</button>
        <p class="job-caption" data-fix-save-note>Saving updates the load in a few seconds; the drawings aren't read again.</p>
        <a class="job-link-button" href="#/job/${encodeURIComponent(projectId)}/${data.status?.results_ready ? "results" : "rooms"}" data-fix-cancel>Cancel</a>
        <div class="job-fix-discard" role="alertdialog" aria-labelledby="job-fix-discard-title" data-fix-discard hidden>
          <p id="job-fix-discard-title">Discard unsaved fixes?</p>
          <button class="job-button secondary" type="button" data-fix-keep>Keep editing</button>
          <button class="job-button" type="button" data-fix-discard-confirm>Discard fixes</button>
        </div>
        <p class="job-note" role="status" id="job-fix-status"></p>
      </div>
    </form>`;
}

// An empty box is sent empty, not as 0, so the server asks for the number instead of saying 0 is out of range.
const typedNumber = (text) => (text === "" || text === undefined ? "" : Number(text));

function value(row, field) {
  const input = row.querySelector(`[data-field="${field}"]`);
  if (!input) return undefined;
  return input.type === "checkbox" ? input.checked : input.value.trim();
}

// Only what the operator changed is sent; the server checks all of it before saving any.
export function collectChanges(form, data) {
  const rooms = [];
  for (const row of form.querySelectorAll("tr[data-room]")) {
    const room = data.rooms.find((item) => item.room_id === row.dataset.room);
    if (!room) continue;
    const change = { room_id: room.room_id };
    const name = value(row, "name");
    if (name !== room.name) change.name = name;
    const use = value(row, "use");
    if (use && use !== room.use_id) change.use = use;
    const area = value(row, "area_m2");
    if (area !== "" && Number(area) !== Number(number(room.area_m2))) change.area_m2 = Number(area);
    const people = value(row, "people");
    if (people !== "" && Number(people) !== Number(number(room.people, 0))) change.people = Number(people);
    const cooled = value(row, "cooled");
    if (cooled !== undefined && cooled !== room.cooled) change.cooled = cooled;
    if (Object.keys(change).length > 1) rooms.push(change);
  }
  const windows = [];
  for (const row of form.querySelectorAll("tr[data-window]")) {
    const target = row.dataset.window;
    const fix = target === "*" ? data.every_window || {} : data.rooms.find((item) => item.label === target)?.window_fix || {};
    const change = { room: target };
    const glass = value(row, "glass");
    if (glass === "drawings") {
      if (fix.glass) change.glass = "drawings";
    } else if (glass === "other") {
      const typed = { u_value_w_m2k: typedNumber(value(row, "glass_u")), shgc: typedNumber(value(row, "glass_shgc")), source: value(row, "glass_source") };
      if (!fix.glass || typed.u_value_w_m2k !== fix.glass.u_value_w_m2k || typed.shgc !== fix.glass.shgc || typed.source !== (fix.glass.source || ""))
        change.glass = typed;
    } else {
      const preset = data.glass_presets.find((item) => item.id === glass);
      if (!fix.glass || fix.glass.u_value_w_m2k !== preset.u_value_w_m2k || fix.glass.shgc !== preset.shgc)
        change.glass = { preset: glass };
    }
    const blinds = value(row, "blinds");
    if (blinds && blinds !== fix.blinds) change.blinds = blinds;
    else if (!blinds && fix.blinds) change.blinds = "drawings";
    const kind = value(row, "shade_kind");
    if (kind === "none") {
      if (fix.shade !== null) change.shade = "none";
    } else if (kind) {
      const shade = { kind, depth_m: typedNumber(value(row, "shade_depth")) };
      const gap = value(row, "shade_gap");
      if (gap !== "") shade.gap_m = Number(gap);
      const old = fix.shade || {};
      if (old.kind !== shade.kind || old.depth_m !== shade.depth_m || (old.gap_m ?? "") !== (shade.gap_m ?? "")) change.shade = shade;
    } else if (fix.shade !== undefined) {
      change.shade = "drawings";
    }
    if (Object.keys(change).length > 1) windows.push(change);
  }
  return { rooms, windows };
}

async function updateLoad(projectId, phase, line, label) {
  await runCalculation(projectId, phase, "Quick fixes", () => {
    line.textContent = label;
  });
}

// After quick fixes are saved: brings the building load, then the final load, up to date, as far as the job has got.
// Returns what was updated: "final", "building" or "" (no load yet). Shared by the Fix tab and the Rooms tab.
export async function updateLoadAfterFixes(projectId, status, line) {
  let updated = "";
  if (status.phase1_complete || status.result_exists) {
    await updateLoad(projectId, "phase1_base_room", line, "Updating the building load…");
    updated = "building";
  }
  if (status.phase2_complete || status.results_ready || status.result_exists) {
    await updateLoad(projectId, "full", line, "Updating the final load…");
    updated = "final";
  }
  if (updated && !(await waitForFreshView(projectId))) {
    const error = new Error(STILL_SAVING);
    error.stillSaving = true;
    throw error;
  }
  return updated;
}

export async function renderFix(projectId) {
  const data = await getJson(`/api/quick-fix${query(projectId)}`);
  return {
    status: data.status,
    statusLine: null,
    content: content(data, projectId),
    bind: () => {
      const form = document.querySelector("#job-fix-form");
      const line = document.querySelector("#job-fix-status");
      const save = document.querySelector("#job-fix-save");
      form.querySelectorAll('[data-field="glass"]').forEach((select) => {
        select.addEventListener("change", () => {
          select.closest(".job-fix-glass").querySelector(".job-fix-other").hidden = select.value !== "other";
        });
      });
      form.querySelectorAll('[data-field="shade_kind"]').forEach((select) => {
        select.addEventListener("change", () => {
          select.closest(".job-fix-shade").querySelector(".job-fix-other").hidden = !select.value || select.value === "none";
        });
      });
      // Unsaved fixes aren't lost by accident: closing or reloading the tab, or leaving for another screen, asks first.
      // Unsaved means the form still differs from what was last saved: a value typed and changed back isn't a change.
      let savedState = JSON.stringify({ rooms: [], windows: [] });
      const unsaved = () => JSON.stringify(collectChanges(form, data)) !== savedState;
      const warnUnload = (event) => { if (unsaved()) { event.preventDefault(); event.returnValue = ""; } };
      const guardLinks = (event) => {
        const link = event.target.closest("a[href]");
        if (!link || form.contains(link) || !unsaved()) return;
        if (!window.confirm("Leave without saving your fixes? They will be lost.")) event.preventDefault();
      };
      const stop = () => {
        window.removeEventListener("beforeunload", warnUnload);
        document.removeEventListener("click", guardLinks, true);
        window.removeEventListener("hashchange", stop);
      };
      // Cancel leaves at once when nothing is unsaved; otherwise it asks first, in the save bar.
      const cancel = form.querySelector("[data-fix-cancel]");
      const discard = form.querySelector("[data-fix-discard]");
      const keep = form.querySelector("[data-fix-keep]");
      const closeDiscard = () => { discard.hidden = true; cancel.focus(); };
      cancel.addEventListener("click", (event) => {
        if (!unsaved()) return;
        event.preventDefault();
        discard.hidden = false;
        keep.focus();
      });
      keep.addEventListener("click", closeDiscard);
      discard.addEventListener("keydown", (event) => { if (event.key === "Escape") closeDiscard(); });
      form.querySelector("[data-fix-discard-confirm]").addEventListener("click", () => {
        stop();
        location.hash = cancel.getAttribute("href");
      });
      window.addEventListener("beforeunload", warnUnload);
      document.addEventListener("click", guardLinks, true);
      window.addEventListener("hashchange", stop);
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const changes = collectChanges(form, data);
        if (!changes.rooms.length && !changes.windows.length) {
          line.textContent = "Nothing has changed.";
          return;
        }
        save.disabled = true;
        line.textContent = "Saving…";
        let saved = null;
        try {
          saved = await sendJson("/api/quick-fix", { project_id: projectId, ...changes, reviewer: "Quick fixes" });
          savedState = JSON.stringify(changes);
          line.textContent = `Saved: ${saved.applied.join(" ")} Updating the load…`;
          navigate(projectId, await updateLoadAfterFixes(projectId, data.status || {}, line) === "final" ? "results" : "rooms");
        } catch (error) {
          // Once the fixes are saved, a failed update must not read as a failed save: saving again only retries it.
          line.textContent = error.stillSaving ? error.message : saved
            ? `Saved, but the load didn't update: ${error.message} Save again to retry the update.`
            : `Not saved: ${error.message}`;
          save.disabled = false;
        }
      });
    },
  };
}

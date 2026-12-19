import { getJson, escapeHtml, fmt, navigate, plainNote } from "./api.js";
import { joinPanel, bindJoins } from "./joins.js";
import { keepEnvelopeChange, keptEnvelope, keepRoomChange, keptRoomFields, keepSizeChange, keptSizes } from "./summary.js";
import { planSvg, lineLegend } from "./plan.js";

const query = (projectId) => `?project_id=${encodeURIComponent(projectId)}`;
const ESTIMATED_AREAS = new Set(["ai_outline", "remainder", "estimate"]);
const ASSUMED_AREAS = new Set(["sheet_scale", "printed_dimensions"]);
const NOT_COOLED_STATES = new Set(["not_cooled", "sized_separately", "left_out"]);
let nameFlash = { projectId: "", roomId: "", text: "" };

function norm(value) {
  return String(value || "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

// A report row is this room's by the room list's identity (source_room_id) when it has one: the name alone can be
// another level's room ("Storage" on the Basement and on the First Floor).
function sameRoom(row, room) {
  if (row.source_room_id) return row.source_room_id === room.room_id;
  return row.room_id === room.room_id || norm(row.room_name) === norm(room.name);
}

function roomSurfaces(plan, room) {
  return (plan.phase1_report?.phase1_surface_audit || []).filter((row) =>
    sameRoom(row, room),
  );
}

function roomAssumptions(plan, room) {
  return (plan.phase1_report?.phase1_assumptions || []).filter(
    (row) =>
      row.room_id === room.room_id || norm(row.room_name) === norm(room.name),
  );
}

function sourceOf(surface) {
  const label = String(surface.label || "");
  const match = label.match(/\bto\s+(.+)$/i);
  if (match) return match[1].replace(/[.,;]+$/g, "");
  return (
    {
      external: "outside",
      adjacent_tenancy: "neighbouring tenancies",
      mall: "conditioned mall",
      conditioned_space: "conditioned space",
      ground: "ground",
    }[surface.boundary_condition] ||
    String(surface.surface_type || "envelope surface").replaceAll("_", " ")
  );
}

function groupSurfaces(surfaces) {
  const groups = new Map();
  for (const surface of surfaces) {
    const type = String(surface.surface_type || "");
    const face = type.includes("wall")
      ? sourceOf(surface)
      : type.includes("window") || type.includes("glazing")
        ? "Shopfront glazing"
        : type.includes("floor")
          ? "Floor slab"
          : type.includes("roof")
            ? "Roof"
            : type.includes("ceiling")
              ? "Ceiling"
              : sourceOf(surface);
    const key = `${type.includes("wall") ? "wall" : type}:${face}`;
    if (!groups.has(key)) {
      groups.set(key, {
        face,
        type,
        count: 0,
        area: 0,
        weightedU: 0,
        kw: 0,
        missingArea: false, missingU: false, missingLoad: false,
        surfaces: [],
      });
    }
    const group = groups.get(key);
    const area = surface.area_m2 == null ? NaN : Number(surface.area_m2);
    const u = surface.u_value_w_m2k == null ? NaN : Number(surface.u_value_w_m2k);
    const kw = surface.total_kw == null ? NaN : Number(surface.total_kw);
    group.count += 1;
    if (Number.isFinite(area)) group.area += area;
    else group.missingArea = true;
    if (Number.isFinite(area) && Number.isFinite(u)) group.weightedU += area * u;
    else group.missingU = true;
    if (Number.isFinite(kw)) group.kw += kw;
    else group.missingLoad = true;
    group.surfaces.push(surface);
  }
  return [...groups.values()].map((group) => ({
    ...group,
    area: group.missingArea ? null : group.area,
    kw: group.missingLoad ? null : group.kw,
    u: !group.missingU && !group.missingArea && group.area ? group.weightedU / group.area : null,
  }));
}

function surfaceTitle(group) {
  if (group.type.includes("wall")) {
    return `${group.count} wall${group.count === 1 ? "" : "s"} to ${group.face}`;
  }
  return group.face;
}

function beyondText(group) {
  const surface = group.surfaces[0] || {};
  const temperature = surface.boundary_temperature_c;
  const beyond = surface.boundary_source || "Beyond it is unresolved";
  return `${beyond}${temperature == null ? "" : ` ${fmt(temperature)} °C`}`;
}

function roomState(room) {
  if (room.kind === "refrigeration" || room.state === "sized_separately") {
    return `<span class="job-refrig">Not in this load <small>Refrigeration</small></span>`;
  }
  return (
    {
      done: "Calculated",
      finding_surfaces: "Working out walls and roof",
      finding_area: "Working out its area",
      needs_area: "Type the area",
      needs_use: "Say what the room is used for",
      left_out: "Left out",
      not_cooled: "Not cooled",
    }[room.state] || "Not calculated yet"
  );
}

function roomRows(rooms, selected) {
  return rooms
    .map((room) => {
      const selectedClass = room.room_id === selected.room_id ? "selected" : "";
      const area = room.area_m2 == null ? "unknown" : `${fmt(room.area_m2)} m²`;
      const load = room.phase1_kw == null ? "unknown" : `${fmt(room.phase1_kw)} kW`;
      const noOutline = !room.has_outline
        ? `<small class="job-row-source">No outline</small>`
        : "";
      const source = room.area_label
        ? `<small class="job-row-source">${escapeHtml(room.area_label)}</small>`
        : "";
      return `<tr class="${selectedClass}">
        <th scope="row"><button class="job-room-select" data-room="${escapeHtml(room.room_id)}" aria-current="${room.room_id === selected.room_id ? "true" : "false"}">${escapeHtml(room.display_name || room.name)}</button>${source}${noOutline}</th>
        <td>${area}</td>
        <td>${load}</td>
        <td>${roomState(room)}</td>
      </tr>`;
    })
    .join("");
}

export function roomTable(rooms, selected = {}) {
  return `<div class="job-table-wrap"><table class="job-room-table">
    <thead><tr><th scope="col">Room</th><th scope="col">Area</th><th scope="col">Building load</th><th scope="col">Status</th></tr></thead>
    <tbody>${roomRows(rooms, selected)}</tbody>
  </table></div>`;
}

function floorRoomLists(plan, selected, projectId) {
  const rooms = plan.rooms || [];
  const selectedLevel = selected.level || "Floor plan";
  const byLevel = new Map();
  for (const room of rooms) {
    const level = room.level || "Floor plan";
    if (!byLevel.has(level)) byLevel.set(level, []);
    byLevel.get(level).push(room);
  }
  const levels = [selectedLevel, ...[...byLevel.keys()].filter((level) => level !== selectedLevel)];
  const switcher = levels.length > 1 ? `<div class="job-floor-switch"><label for="job-floor-select">Floor</label><select id="job-floor-select" data-floor-switch aria-controls="job-floor-panels">${levels.map((level) => `<option value="${escapeHtml(level)}"${level === selectedLevel ? " selected" : ""}>${escapeHtml(level)}</option>`).join("")}</select></div>` : "";
  const panels = levels.map((level) => {
    const floorRooms = byLevel.get(level) || [];
    const cooled = floorRooms.filter((room) => !NOT_COOLED_STATES.has(room.state));
    const notCooled = floorRooms.filter((room) => NOT_COOLED_STATES.has(room.state));
    const pages = (plan.pages || []).filter((page) => {
      const outlines = (plan.outlines || []).filter((outline) => outline.page === page.page && outline.points?.length >= 3);
      if (!outlines.length) return false;
      const pageLevels = new Set([page.level_name].filter(Boolean));
      outlines.forEach((outline) => {
        if (outline.level) pageLevels.add(outline.level);
        const match = rooms.find((room) => room.room_id === outline.room_id);
        if (match) pageLevels.add(match.level || "Floor plan");
      });
      rooms.filter((room) => room.source_pages?.includes(page.page)).forEach((room) => pageLevels.add(room.level || "Floor plan"));
      // A plan without a matching room floor remains reachable on every floor.
      return pageLevels.has(level) || !levels.some((knownLevel) => pageLevels.has(knownLevel));
    });
    return `<div class="job-floor-rooms" data-floor-panel="${escapeHtml(level)}"${level === selectedLevel ? "" : " hidden"}>
      ${planSvg({ ...plan, pages }, { selectedRoom: selected.room_id, onSelect: (id) => navigate(projectId, "rooms", id) })}
      ${lineLegend()}
      <h3>${level === selectedLevel ? "Rooms on this floor" : `Rooms on ${escapeHtml(level)}`}</h3>
      ${cooled.length ? roomTable(cooled, selected) : ""}
      ${notCooled.length ? `<details class="job-not-cooled"><summary>${notCooled.length} ${notCooled.length === 1 ? "room" : "rooms"} not cooled on this floor</summary>${roomTable(notCooled, selected)}</details>` : ""}
    </div>`;
  }).join("");
  return `${switcher}<div id="job-floor-panels">${panels}</div>`;
}

function areaClass(room) {
  if (ESTIMATED_AREAS.has(room.area_basis)) return "estimated";
  if (ASSUMED_AREAS.has(room.area_basis)) return "assumed";
  return "";
}

function surfaceRows(groups) {
  return groups
    .map(
      (group) => `<tr>
      <th scope="row">${escapeHtml(surfaceTitle(group))}</th>
      <td>${group.area == null ? "unknown" : `${fmt(group.area)} m²`}</td>
      <td>${group.u == null ? "unknown" : fmt(group.u, 2)}</td>
      <td title="${escapeHtml(
        group.surfaces
          .map((surface) => surface.boundary_source || "")
          .filter(Boolean)
          .join("; "),
      )}">${escapeHtml(beyondText(group))}</td>
      <td>${group.kw == null ? "unknown" : `${fmt(group.kw)} kW`}</td>
    </tr>`,
    )
    .join("");
}

function useOptions(uses, room) {
  if (!uses.length) return "";
  return `<label class="job-field"><span>What is the room used for?</span>
    <select data-room-use="${escapeHtml(room.room_id)}"><option value="">Choose a use</option>
      ${uses
        .map(
          ([id, name]) =>
            `<option value="${escapeHtml(id)}" ${room.use?.taxonomy_id === id ? "selected" : ""}>${escapeHtml(name)}</option>`,
        )
        .join("")}
    </select>
  </label>`;
}

// A typed wall length or window size (quick_fix_service: wall_lengths, window_sizes) changes that wall's or window's
// area only; the room's outline and floor area stay as drawn. Shown as kept, else typed, else drawn.
const metres = (value) => (value == null || !Number.isFinite(Number(value)) ? "" : String(Math.round(Number(value) * 1000) / 1000));
const windowHeight = (opening) => (opening.head_height_m != null && opening.sill_height_m != null ? opening.head_height_m - opening.sill_height_m : null);

function sizesForm(envelope, kept) {
  const keptLength = new Map((kept?.wall_lengths || []).map((row) => [`${row.trace_id}:${row.edge_index}`, row.length_m]));
  const keptWindow = new Map((kept?.window_sizes || []).map((row) => [row.opening_key, row]));
  const edges = (envelope.edges || []).filter((edge) => edge.trace_id && edge.length_m != null);
  const openings = (envelope.openings || []).filter((opening) => opening.opening_id && opening.width_m != null && windowHeight(opening) != null);
  if (!edges.length) return "";
  const shown = (map, key, typed, drawn) => (map.has(key) ? (map.get(key) ?? drawn) : typed ?? drawn);
  const wallFields = edges.map((edge, index) => {
    const key = `${edge.trace_id}:${edge.index}`;
    return `<label class="job-field"><span>Wall ${index + 1} length in metres <small class="job-muted">(drawn ${metres(edge.length_m)} m)</small></span>
      <input type="number" min="0.1" max="200" step="0.01" data-length data-trace="${escapeHtml(edge.trace_id)}" data-edge="${edge.index}"
        data-drawn="${metres(edge.length_m)}" data-typed="${metres(edge.typed_length_m)}" value="${metres(shown(keptLength, key, edge.typed_length_m, edge.length_m))}"></label>`;
  }).join("");
  const windowFields = openings.map((opening) => {
    const keptRow = keptWindow.get(opening.opening_id);
    const typed = opening.typed_size || {};
    const width = keptWindow.has(opening.opening_id) ? keptRow.width_m ?? opening.width_m : typed.width_m ?? opening.width_m;
    const height = keptWindow.has(opening.opening_id) ? keptRow.height_m ?? windowHeight(opening) : typed.height_m ?? windowHeight(opening);
    const name = opening.mark ? `Window ${escapeHtml(opening.mark)}` : "Window";
    return `<fieldset class="job-window-size" data-window="${escapeHtml(opening.opening_id)}" data-drawn-width="${metres(opening.width_m)}"
        data-drawn-height="${metres(windowHeight(opening))}" data-typed-width="${metres(typed.width_m)}" data-typed-height="${metres(typed.height_m)}"><legend>${name} <small class="job-muted">(drawn ${metres(opening.width_m)} × ${metres(windowHeight(opening))} m)</small></legend>
      <label class="job-field"><span>Width in metres</span><input type="number" min="0.1" max="30" step="0.01" data-window-width value="${metres(width)}"></label>
      <label class="job-field"><span>Height in metres</span><input type="number" min="0.1" max="10" step="0.01" data-window-height value="${metres(height)}"></label>
    </fieldset>`;
  }).join("");
  return `<form id="job-sizes-form">
    <h3>Wall lengths and window sizes</h3>
    <p class="job-caption">A typed length changes that wall's area only; the room's outline and floor area stay as drawn. Clear a field to go back to the drawing.</p>
    <fieldset><legend>Wall lengths</legend>${wallFields}</fieldset>
    ${windowFields}
    <button class="job-button" type="submit">Change the sizes</button>${kept ? ' <span class="job-kept-note">(not applied yet)</span>' : ""}
  </form>`;
}

export function roomDetails(plan, savedRoom, status, uses, editor = {}) {
  // The name the room shows when nobody has renamed it ("Storage (Basement)" when a label repeats across levels).
  const drawingName = savedRoom.default_name || savedRoom.name;
  // Changes kept for Apply changes show in place of the saved values, marked as not applied yet.
  const kept = keptRoomFields(plan.project_id || "", savedRoom.room_id);
  const room = {
    ...savedRoom,
    ...("name" in kept ? { display_name: kept.name } : {}),
    ...("area_m2" in kept ? { area_m2: kept.area_m2 } : {}),
    ...("use" in kept ? { use: { ...(savedRoom.use || {}), taxonomy_id: kept.use, taxonomy_label: uses.find(([id]) => id === kept.use)?.[1] } } : {}),
  };
  const notApplied = (field) => (field in kept ? ' <span class="job-kept-note">(not applied yet)</span>' : "");
  const savedHeight = status.room_heights?.[room.room_id];
  const height = "ceiling_height_mm" in kept ? { ...(savedHeight || {}), ceiling_height_mm: kept.ceiling_height_mm, origin: "kept" } : savedHeight;
  const surfaces = roomSurfaces(plan, room);
  const assumptions = roomAssumptions(plan, room);
  const groups = groupSurfaces(surfaces);
  const walls = surfaces.filter((row) =>
    String(row.surface_type || "").includes("wall"),
  );
  if (editor.height) {
    return `<section class="job-panel job-room-detail" aria-labelledby="room-detail-title">
      <button class="job-link-button" data-back-room>Back to the room</button>
      <h2 id="room-detail-title">Change the ceiling height</h2>
      <form id="job-height-form">
        <label class="job-field"><span>Ceiling height in metres</span><input name="height" type="number" min="1.8" max="15" step="0.01" required value="${height?.ceiling_height_mm != null ? fmt(height.ceiling_height_mm / 1000, 2) : ""}"></label>
        <button class="job-button" type="submit">Change the height</button>
        <p class="job-note" role="status" id="job-editor-message"></p>
      </form>
    </section>`;
  }
  const keptWalls = keptEnvelope(plan.project_id || "", room.room_id);
  const keptSize = keptSizes(plan.project_id || "", room.room_id);
  if (editor.envelope) {
    const savedEnvelope = status.envelope?.[room.room_id] || {};
    // Walls and roof kept for Apply changes show as chosen, so reopening the form doesn't lose them.
    const keptBoundary = new Map((keptWalls?.edges || []).map((edge) => [edge.index, edge.boundary]));
    const envelope = keptWalls ? { ...savedEnvelope, roof: keptWalls.roof,
      edges: (savedEnvelope.edges || []).map((edge) => ({ ...edge, boundary: keptBoundary.get(edge.index) ?? edge.boundary })) } : savedEnvelope;
    const trace = envelope.traces?.[0] || {};
    const edges = envelope.edges || [];
    const edgeFields = edges
      .map(
        (
          edge,
          index,
        ) => `<label class="job-field"><span>Wall ${index + 1}</span>
        <select name="edge-${edge.index}">
          ${[
            ["unknown", "Not resolved"],
            ["external", "Outside"],
            ["mall", "Air-conditioned mall"],
            ["adjacent_tenancy", "Neighbouring tenancy"],
            ["internal", "Conditioned room"],
            ["unconditioned", "Unconditioned space"],
          ]
            .map(
              ([value, label]) =>
                `<option value="${value}" ${edge.boundary === value ? "selected" : ""}>${label}</option>`,
            )
            .join("")}
        </select>
      </label>`,
      )
      .join("");
    return `<section class="job-panel job-room-detail" aria-labelledby="room-detail-title">
      <button class="job-link-button" data-back-room>Back to the room</button>
      <h2 id="room-detail-title">Change the walls or roof</h2>
      ${
        edges.length
          ? `<form id="job-envelope-form" data-trace="${escapeHtml(trace.trace_id || edges[0]?.trace_id || "")}">
          <fieldset><legend>Wall boundaries</legend>${edgeFields}</fieldset>
          <label class="job-field"><span>Above this room</span><select name="roof">
            <option value="unknown" ${envelope.roof === "unknown" ? "selected" : ""}>Not resolved</option>
            <option value="not_exposed" ${envelope.roof === "not_exposed" ? "selected" : ""}>Floor or conditioned space above</option>
            <option value="exposed" ${envelope.roof === "exposed" ? "selected" : ""}>Exposed roof above</option>
          </select></label>
          <button class="job-button" type="submit" ${trace.trace_id ? "" : "disabled"}>Change the walls and roof</button>
          <p class="job-note" role="status" id="job-editor-message"></p>
        </form>
        ${sizesForm(savedEnvelope, keptSize)}`
          : `<p class="job-muted">No wall outline is available to edit for this room.</p>`
      }
    </section>`;
  }

  const areaLabel = room.area_label || "Area source not recorded";
  const areaValue =
    room.area_m2 == null ? "unknown" : `${fmt(room.area_m2)} m²`;
  const heightValue =
    height?.ceiling_height_mm == null
      ? "unknown"
      : `${fmt(height.ceiling_height_mm / 1000, 2)} m`;
  const areaNote =
    room.area_label ||
    (room.area_m2 == null
      ? "The area is still being worked out."
      : "Area source not recorded.");
  const surfaceTable = groups.length
    ? `<div class="job-surface-table"><table>
        <thead><tr><th scope="col">Surface</th><th scope="col">m²</th><th scope="col">U</th><th scope="col">Beyond it</th><th scope="col">kW</th></tr></thead>
        <tbody>${surfaceRows(groups)}</tbody>
      </table></div>`
    : `<p class="job-muted">Surface details will appear as the room boundaries are worked out.</p>`;
  const wallList = walls.length
    ? `<button class="job-link-button" data-wall-list>${editor.showWalls ? "Hide each wall" : "See each wall on the plan"}</button>
      ${
        editor.showWalls
          ? `<ol class="job-wall-list">${walls
              .map(
                (wall) =>
                  `<li><b>${escapeHtml(wall.label || "Wall")}</b><span>${wall.area_m2 == null ? "unknown" : fmt(wall.area_m2)} m²; U ${wall.u_value_w_m2k == null ? "unknown" : fmt(wall.u_value_w_m2k, 2)} W/m²K; ${wall.total_kw == null ? "unknown" : fmt(wall.total_kw)} kW</span></li>`,
              )
              .join("")}</ol>`
          : ""
      }`
    : "";
  const assumptionList = assumptions.length
    ? `<ul class="job-assumptions">${assumptions
        .map(
          (item) =>
            `<li>${escapeHtml(plainNote(item.reason || item.component || "Assumption recorded"))} <button class="job-link-button" data-edit-envelope>Change</button></li>`,
        )
        .join("")}</ul>`
    : `<p class="job-muted">No assumptions are recorded for this room’s building load.</p>`;
  const useEditor = room.kind !== "refrigeration" && room.kind !== "not_a_room" ? useOptions(uses, room) : "";
  const useReason = room.use?.rationale ? `<p class="job-caption" data-room-use-reason>${escapeHtml(room.use.rationale)} Confidence: ${escapeHtml(room.use.confidence_band || "not recorded")}.</p>` : "";
  const factors = room.use?.use_assessment?.factors || [];
  const useFactors = factors.length ? `<details><summary>Why this use was selected</summary><ul class="job-assumptions">${factors.map((factor) => `<li>${escapeHtml(factor.reason)} (${factor.weight == null ? "unknown" : fmt(factor.weight, 0)} points)</li>`).join("")}</ul></details>` : "";
  return `<section class="job-panel job-room-detail" aria-labelledby="room-detail-title">
    <h2 class="job-room-title" id="room-detail-title">${escapeHtml(room.display_name || room.name)}</h2>
    ${editor.desk ? `<p class="job-room-state" data-room-state>${roomState(room)}</p>` : ""}
    <form class="job-room-name" data-room-name-form>
      <label for="room-name">Name</label>
      <input id="room-name" name="name" data-room-name value="${escapeHtml(room.display_name || room.name)}" maxlength="80" autocomplete="off">
      <button class="job-button secondary" type="submit">Change name</button>${notApplied("name")}
      ${drawingName && room.display_name !== drawingName ? `<button type="button" class="job-link-button" data-room-drawing-name="${escapeHtml(drawingName)}">Use the drawing's name: ${escapeHtml(drawingName)}</button>` : ""}
      <p class="job-note" role="status" data-room-name-message></p>
    </form>
    <p class="job-room-use">${escapeHtml(room.use?.taxonomy_label || (room.kind === "refrigeration" ? "Refrigeration" : "Cooled room"))}${notApplied("use")}</p>
    ${useReason}${useFactors}${useEditor}
    ${room.occupancy?.value != null ? `<p class="job-caption" data-room-occupancy><strong>Design occupants (operating loads): ${fmt(room.occupancy.value, 0)}</strong><br>${escapeHtml(room.occupancy.rationale || "Saved occupancy; source not recorded.")}</p>` : ""}
    <dl class="job-key-facts">
      <div><dt>Floor area</dt><dd class="${areaClass(room)}" title="${escapeHtml(areaLabel)}">${escapeHtml(areaValue)}${notApplied("area_m2")}</dd></div>
      <div><dt>Ceiling height</dt><dd class="${height?.origin === "preliminary_fallback" ? "assumed" : ""}" title="${escapeHtml(height?.origin || "Height source not recorded")}">${escapeHtml(heightValue)}${notApplied("ceiling_height_mm")} <button class="job-link-button" data-edit-height>Change</button></dd></div>
      <div><dt>Building load</dt><dd>${room.phase1_kw == null ? "Not calculated yet" : `${fmt(room.phase1_kw)} kW`}</dd></div>
    </dl>
    <p class="job-caption">Area: ${escapeHtml(areaNote)} Height: ${escapeHtml(height?.origin === "kept" ? "Your height, not applied yet" : height?.origin === "preliminary_fallback" ? "Typical height" : height?.origin ? "Matched to drawing evidence" : "Height not available yet")}.</p>
    <h3>What the load is worked out from</h3>
    ${keptWalls || keptSize ? '<p class="job-kept-note" data-envelope-kept>Walls, roof or windows changed, not applied yet: the figures below are from before the change.</p>' : ""}
    ${surfaceTable}${wallList}
    <h3>What the AI assumed</h3>
    ${assumptionList}
    <div class="job-editor-actions">
      <a class="job-button secondary" href="#/job/${encodeURIComponent(plan.project_id || "")}/fix">Quick fixes for every room</a>
      <button class="job-button secondary" data-edit-area>Correct the area</button>
      <button class="job-button secondary" data-edit-envelope>Change a wall or the roof</button>
    </div>
  </section>`;
}

export function needsYou(plan, projectId) {
  const rows = (plan.rooms || []).filter((room) =>
    ["needs_area", "needs_use"].includes(room.state),
  );
  if (!rows.length) return "";
  const items = rows
    .map((room) => {
      if (room.state === "needs_area") {
        const keptArea = keptRoomFields(projectId, room.room_id).area_m2;
        return `<li><form class="job-area-need" data-room-id="${escapeHtml(room.room_id)}">
          <label for="area-${escapeHtml(room.room_id)}">Type the area of ${escapeHtml(room.name)}</label>
          <div class="job-inline-edit"><input id="area-${escapeHtml(room.room_id)}" name="area" type="number" min="0.5" max="20000" step="0.1" inputmode="decimal" required aria-label="Area of ${escapeHtml(room.name)} in square metres"${keptArea != null ? ` value="${escapeHtml(String(keptArea))}"` : ""}><span>m²</span><button class="job-button secondary" type="submit">Change area</button></div>
          <p class="job-note" role="status">${keptArea != null ? "Changed, not applied yet." : ""}</p>
        </form></li>`;
      }
      return `<li><a href="#/job/${encodeURIComponent(projectId)}/rooms/${encodeURIComponent(room.room_id)}">Say what the ${escapeHtml(room.name)} is used for</a></li>`;
    })
    .join("");
  return `<section class="job-needs" aria-labelledby="needs-title">
    <h2 id="needs-title">${rows.every((room) => room.state === "needs_area")
      ? `${rows.length} ${rows.length === 1 ? "room needs" : "rooms need"} an area`
      : `${rows.length} ${rows.length === 1 ? "room needs" : "rooms need"} you`}</h2>
    <ul>${items}</ul>
  </section>`;
}

export function resultEvidence(plan, foldUncounted = false) {
  const remaining = plan.phase1_report?.supervisor_exceptions || [];
  const exceptionPanel = remaining.length
    ? `<section class="job-panel" data-model-exceptions><h2>Unresolved drawing checks</h2><p>The building load covers the supported inputs. These checks remain unresolved.</p><ul>${remaining.map((row) => `<li>${escapeHtml(row.message)}</li>`).join("")}</ul></section>` : "";
  // Which cooled rooms aren't in the load, and why: filled from the job summary (summary.js fillCounts), the one count
  // every screen shows. The saved building-load report's own list could lag the live rooms.
  const partial = `<section class="job-panel" data-uncounted data-phase1-partial aria-live="polite" hidden></section>`;
  const partialPanel = foldUncounted ? `<details class="job-desk-uncounted"><summary>Rooms not counted in the saved load</summary>${partial}</details>` : partial;
  const assumed = (plan.phase1_report?.supervisor_assumptions || []).map((row) => row.message);
  const assumptionPanel = assumed.length
    ? `<section class="job-panel job-collapsible-panel" data-result-assumptions><details><summary><h2>${assumed.length} ${assumed.length === 1 ? "assumption" : "assumptions"} in this result</h2></summary><p>These parts use a labelled assumption or a check the drawings didn't answer.</p><ul>${assumed.map((text) => `<li>${escapeHtml(plainNote(text))}</li>`).join("")}</ul></details></section>` : "";
  const notOnPlan = plan.rooms_not_on_plan || [];
  const notOnPlanPanel = notOnPlan.length
    ? `<section class="job-panel" data-rooms-not-on-plan><h2>Not counted as rooms</h2><ul>${notOnPlan.map((row) => `<li>${escapeHtml(row.reason)}</li>`).join("")}</ul></section>` : "";
  return `${exceptionPanel}${partialPanel}${assumptionPanel}${notOnPlanPanel}`;
}

function renderLayout(plan, status, roomId, uses, projectId, editor = {}) {
  const rooms = plan.rooms || [];
  const room =
    rooms.find((item) => item.room_id === roomId) ||
    rooms.find(
      (item) => item.kind !== "refrigeration" && item.state !== "left_out",
    ) ||
    rooms[0];
  if (!room) {
    return {
      room: null,
      content: `<section class="job-panel"><h2>Rooms will appear as the drawing set is read</h2></section>`,
    };
  }
  const level = room.level || "Floor plan";
  const pages = room.source_pages?.length
    ? `Drawing page${room.source_pages.length === 1 ? "" : "s"} ${room.source_pages.join(", ")}`
    : "";
  const left = `<section class="job-panel job-room-plan" aria-labelledby="floor-title">
    <div class="job-section-title"><h2 id="floor-title">${escapeHtml(level)}</h2>${pages ? `<span>${escapeHtml(pages)}</span>` : ""}</div>
    ${floorRoomLists(plan, room, projectId)}
  </section>`;
  const right = roomDetails(plan, room, status, uses, editor);
  return {
    room,
    content: `${needsYou(plan, projectId)}${joinPanel(plan)}${resultEvidence(plan)}<div class="job-columns job-rooms-layout">${left}${right}</div>`,
  };
}

export async function renderRooms(project, projectId, roomId = "") {
  const plan = await getJson(`/api/job-plan${query(projectId)}`);
  const status = plan.status || {};
  const needsUse = (plan.rooms || []).some(
    (room) => room.state === "needs_use",
  );
  const model = needsUse
    ? await getJson(
        `/api/ai-preliminary-model${query(projectId)}&view=workspace`,
      )
    : {};
  const uses = Object.entries(plan.room_use_options || model.room_scope?.uses || {}).filter(
    ([id]) => id !== "not_a_room",
  );
  const layout = renderLayout(plan, status, roomId, uses, projectId);
  const areaCount = (plan.rooms || []).filter(
    (room) => room.state === "finding_area",
  ).length;
  const needsCount = (plan.rooms || []).filter((room) =>
    ["needs_area", "needs_use"].includes(room.state),
  ).length;
  const surfaceCount = (plan.rooms || []).filter(
    (room) => room.state === "finding_surfaces",
  ).length;
  let statusLine =
    "The AI is working through each room’s walls, roof and floor.";
  if (status.phase1_complete)
    statusLine = "The building load is calculated for every room the drawings resolved.";
  else if (areaCount)
    statusLine = `The AI is working out the area of ${areaCount} ${areaCount === 1 ? "room" : "rooms"}.`;
  else if (surfaceCount)
    statusLine = `The AI is working out the boundaries of ${surfaceCount} ${surfaceCount === 1 ? "room" : "rooms"}.`;
  if (needsCount) statusLine = null;
  return {
    content: layout.content,
    status,
    statusLine,
    bind: () => {
      bindRoomActions(projectId, layout.room, plan, status, uses);
      bindJoins(projectId, () => window.dispatchEvent(new HashChangeEvent("hashchange")));
    },
  };
}

export function bindRoomActions(projectId, room, plan, status, uses, options = {}) {
  document.querySelector("[data-floor-switch]")?.addEventListener("change", (event) => {
    const first = (plan.rooms || []).find((item) => (item.level || "Floor plan") === event.currentTarget.value);
    if (first) navigate(projectId, "rooms", first.room_id);
  });
  document.querySelectorAll("[data-room]").forEach((button) => {
    if (button.dataset.bound) return;
    button.dataset.bound = "1";
    button.addEventListener("click", () =>
      navigate(projectId, "rooms", button.dataset.room),
    );
  });

  const rerender = (editor = {}) => {
    if (options.renderDetails) { options.renderDetails(editor); return; }
    const { content } = renderLayout(
      plan,
      status,
      room.room_id,
      uses,
      projectId,
      editor,
    );
    const columns = document.querySelector(".job-main .job-columns");
    const needs = document.querySelector(".job-main .job-needs");
    if (columns)
      columns.outerHTML = content.replace(
        /^<section class="job-needs"[\s\S]*?<\/section>/,
        "",
      );
    else
      document
        .querySelector(".job-main")
        ?.insertAdjacentHTML("beforeend", content);
    needs?.remove();
    bindRoomActions(projectId, room, plan, status, uses, options);
  };

  const nameForm = document.querySelector("[data-room-name-form]");
  if (nameForm && !nameForm.dataset.bound) {
    nameForm.dataset.bound = "1";
    const input = nameForm.querySelector("[data-room-name]");
    const message = nameForm.querySelector("[data-room-name-message]");
    if (nameFlash.projectId === projectId && nameFlash.roomId === room.room_id) {
      message.textContent = nameFlash.text;
      nameFlash = { projectId: "", roomId: "", text: "" };
    }
    // sent: what to save, when it differs from what the field shows. Going back to the drawing's name sends the bare
    // label, which clears the rename, so a level added to a repeated label ("Storage (Basement)") stays up to date.
    const saveName = (sent = "") => {
      const name = sent || input.value.trim();
      message.setAttribute("role", "status");
      if (!name) {
        message.textContent = "Type a name first.";
        return;
      }
      // Kept for Apply changes with the room's other changes: no request, and no load update, per change.
      keepRoomChange(projectId, room.room_id, { name });
      nameFlash = { projectId, roomId: room.room_id, text: "Changed, not applied yet." };
      navigate(projectId, "rooms", room.room_id);
    };
    nameForm.addEventListener("submit", (event) => {
      event.preventDefault();
      saveName();
    });
    nameForm.querySelector("[data-room-drawing-name]")?.addEventListener("click", () => {
      input.value = room.default_name || room.name;
      saveName(room.name);
    });
  }

  document.querySelectorAll("[data-edit-area]").forEach((button) => {
    if (button.dataset.bound) return;
    button.dataset.bound = "1";
    button.addEventListener("click", () => {
      const input = document.querySelector(`#area-${CSS.escape(room.room_id)}`);
      if (input) {
        input.focus();
        return;
      }
      const detail = document.querySelector(".job-room-detail");
      detail?.insertAdjacentHTML(
        "afterbegin",
        `<form class="job-area-need" data-single-area="true"><label for="correct-area">Correct the area of ${escapeHtml(room.name)}</label><div class="job-inline-edit"><input id="correct-area" name="area" type="number" min="0.5" max="20000" step="0.1" required value="${room.area_m2 ?? ""}"><span>m²</span><button class="job-button secondary" type="submit">Change area</button></div><p class="job-note" role="status"></p></form>`,
      );
      bindRoomActions(projectId, room, plan, status, uses, options);
    });
  });

  bindAreaForms(projectId, plan, room);

  document.querySelectorAll("[data-room-use]").forEach((select) => {
    if (select.dataset.bound) return;
    select.dataset.bound = "1";
    select.addEventListener("change", () => {
      if (!select.value) return;
      keepRoomChange(projectId, select.dataset.roomUse, { use: select.value });
      navigate(projectId, "rooms", room.room_id);
    });
  });

  document.querySelectorAll("[data-edit-envelope]").forEach((button) => {
    if (button.dataset.bound) return;
    button.dataset.bound = "1";
    button.addEventListener("click", () => rerender({ envelope: true }));
  });
  document
    .querySelector("[data-edit-height]")
    ?.addEventListener("click", () => rerender({ height: true }));
  document
    .querySelector("[data-back-room]")
    ?.addEventListener("click", () => rerender());
  document.querySelector("[data-wall-list]")?.addEventListener("click", () => {
    rerender({ showWalls: !document.querySelector(".job-wall-list") });
  });

  const envelopeForm = document.querySelector("#job-envelope-form");
  envelopeForm?.addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const current = status.envelope?.[room.room_id] || {};
    const edges = (current.edges || []).map((edge) => ({
      index: edge.index,
      boundary: form.elements[`edge-${edge.index}`].value,
    }));
    // Kept for Apply changes with the room's other changes (step 3, 19 Dec 2026), sent as the form sent it before.
    keepEnvelopeChange(projectId, room.room_id, {
      action: "classify_envelope",
      room_id: room.room_id,
      trace_id: form.dataset.trace,
      edges,
      roof: form.elements.roof.value,
      reviewer: "Job workspace",
      confirm_roof: true,
      confirmed_edges: [],
    });
    navigate(projectId, "rooms", room.room_id);
  });

  const sizesForm = document.querySelector("#job-sizes-form");
  sizesForm?.addEventListener("submit", (event) => {
    event.preventDefault();
    // Only what differs from what's saved is kept: the drawn value (or an empty field) puts a typed one back as drawn.
    const target = (input, drawn) => {
      const text = input.value.trim();
      return text === "" || Math.abs(Number(text) - Number(drawn)) < 0.0005 ? null : Number(text);
    };
    const wall_lengths = [];
    for (const input of sizesForm.querySelectorAll("[data-length]")) {
      const length = target(input, input.dataset.drawn);
      const saved = input.dataset.typed === "" ? null : Number(input.dataset.typed);
      if (length !== saved) wall_lengths.push({ trace_id: input.dataset.trace, edge_index: Number(input.dataset.edge), length_m: length });
    }
    const window_sizes = [];
    for (const field of sizesForm.querySelectorAll("[data-window]")) {
      const width = target(field.querySelector("[data-window-width]"), field.dataset.drawnWidth);
      const height = target(field.querySelector("[data-window-height]"), field.dataset.drawnHeight);
      const asDrawn = width === null && height === null;
      const typed = field.dataset.typedWidth !== "";
      // A window's size is saved whole: a field left as drawn keeps its drawn value.
      const size = asDrawn ? { width_m: null, height_m: null }
        : { width_m: width ?? Number(field.dataset.drawnWidth), height_m: height ?? Number(field.dataset.drawnHeight) };
      const unchanged = typed ? size.width_m === Number(field.dataset.typedWidth) && size.height_m === Number(field.dataset.typedHeight) : asDrawn;
      if (!unchanged) window_sizes.push({ opening_key: field.dataset.window, ...size });
    }
    keepSizeChange(projectId, room.room_id, { wall_lengths, window_sizes });
    navigate(projectId, "rooms", room.room_id);
  });

  const heightForm = document.querySelector("#job-height-form");
  heightForm?.addEventListener("submit", (event) => {
    event.preventDefault();
    const metres = Number(heightForm.elements.height.value);
    if (!Number.isFinite(metres) || metres < 1.8 || metres > 15) {
      heightForm.elements.height.setCustomValidity(
        "Enter a height from 1.8 to 15 metres.",
      );
      heightForm.elements.height.reportValidity();
      return;
    }
    keepRoomChange(projectId, room.room_id, { ceiling_height_mm: Math.round(metres * 1000) });
    navigate(projectId, "rooms", room.room_id);
  });
}

// The area forms ("Type the area of …"), on a room card or in the desk's All rooms list.
export function bindAreaForms(projectId, plan, room = null) {
  document.querySelectorAll(".job-area-need").forEach((form) => {
    if (form.dataset.bound) return;
    form.dataset.bound = "1";
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const targetRoom =
        plan.rooms.find((item) => item.room_id === form.dataset.roomId) || room;
      const area = Number(form.elements.area.value);
      // The quick-fix save's range (quick_fix_service: 0.5 to 20,000 m²), checked here so Apply doesn't refuse it.
      if (!Number.isFinite(area) || area < 0.5 || area > 20000) {
        form.elements.area.setCustomValidity("Enter an area from 0.5 to 20,000 m².");
        form.elements.area.reportValidity();
        return;
      }
      form.elements.area.setCustomValidity("");
      keepRoomChange(projectId, targetRoom.room_id, { area_m2: area });
      form.querySelector(".job-note").textContent = "Changed, not applied yet.";
      navigate(projectId, "rooms", targetRoom.room_id);
    });
  });
}

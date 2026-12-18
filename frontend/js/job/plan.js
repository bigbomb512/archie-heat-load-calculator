import { escapeHtml, fmt } from "./api.js";

const LOAD_COLORS = ["#E3EEF4", "#C9DDE9", "#A9C9DC", "#86B3CE", "#6F9FBF"];

function pageBounds(page, outlines, windows = []) {
  const points = outlines.flatMap((outline) => outline.points || []);
  // Schedule tags may stand outside the room extents; keep their missing marks in view.
  for (const window of windows) {
    if (window.page !== page.page || window.state !== "missing" || window.tag?.x == null || window.tag?.y == null) continue;
    const x = Number(window.tag.x), y = Number(window.tag.y);
    if (Number.isFinite(x) && Number.isFinite(y)) points.push([x - 24, y - 24], [x + 24, y + 12]);
  }
  const xs = points.map((point) => Number(point[0]));
  const ys = points.map((point) => Number(point[1]));
  const imageWidth = Number(page.image_width_px);
  const imageHeight = Number(page.image_height_px);
  const maxX = imageWidth || Math.max(1, ...xs);
  const maxY = imageHeight || Math.max(1, ...ys);
  if (!points.length) return { x: 0, y: 0, width: maxX, height: maxY };

  const minX = Math.min(...xs);
  const minY = Math.min(...ys);
  const pointMaxX = Math.max(...xs);
  const pointMaxY = Math.max(...ys);
  const paddingX = Math.max(24, (pointMaxX - minX) * 0.04);
  const paddingY = Math.max(24, (pointMaxY - minY) * 0.04);
  const x = Math.max(0, minX - paddingX);
  const y = Math.max(0, minY - paddingY);
  return {
    x,
    y,
    width: Math.min(maxX - x, pointMaxX + paddingX - x),
    height: Math.min(maxY - y, pointMaxY + paddingY - y),
  };
}

function loadColor(value, values) {
  if (!Number.isFinite(Number(value))) return LOAD_COLORS[0];
  const low = Math.min(...values);
  const high = Math.max(...values);
  const position = high === low ? 0 : (Number(value) - low) / (high - low);
  return LOAD_COLORS[
    Math.min(LOAD_COLORS.length - 1, Math.floor(position * 5))
  ];
}

function polygonArea(points) {
  let sum = 0;
  points.forEach((point, index) => {
    const next = points[(index + 1) % points.length];
    sum += Number(point[0]) * Number(next[1]) - Number(next[0]) * Number(point[1]);
  });
  return Math.abs(sum) / 2;
}

function boxOf(points) {
  const xs = points.map((point) => Number(point[0]));
  const ys = points.map((point) => Number(point[1]));
  return { width: Math.max(...xs) - Math.min(...xs), height: Math.max(...ys) - Math.min(...ys) };
}

function segmentDistance(point, start, end) {
  const [px, py] = point.map(Number);
  const [ax, ay] = start.map(Number);
  const [bx, by] = end.map(Number);
  const length = (bx - ax) ** 2 + (by - ay) ** 2;
  const t = length ? Math.max(0, Math.min(1, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / length)) : 0;
  return Math.hypot(px - (ax + t * (bx - ax)), py - (ay + t * (by - ay)));
}

// The wall between two traced rooms: rooms are traced to their own face of each wall, so neighbours stand apart by
// the wall's thickness. Each wall's gap is measured from its middle to the nearest other room; the typical (median)
// gap no more than 1.5% of the plan's width (further away isn't a neighbour) sizes the band drawn under the rooms, so
// a shared wall reads as one wall instead of two lines with an empty strip between them (Casa Nova's shop and dining,
// 13 November 2026). The median, not the widest: one wide gap (a duct, a stair void) drew every wall of the
// Turramurra house twice as thick as drawn (20 November 2026).
export function wallWidth(outlines, planWidth) {
  const limit = planWidth * 0.015;
  const gaps = [];
  outlines.forEach((outline, index) => {
    outline.points.forEach((start, edge) => {
      const end = outline.points[(edge + 1) % outline.points.length];
      const middle = [(Number(start[0]) + Number(end[0])) / 2, (Number(start[1]) + Number(end[1])) / 2];
      let nearest = Infinity;
      outlines.forEach((other, otherIndex) => {
        if (otherIndex === index) return;
        other.points.forEach((a, otherEdge) => {
          nearest = Math.min(nearest, segmentDistance(middle, a, other.points[(otherEdge + 1) % other.points.length]));
        });
      });
      if (nearest > 0.5 && nearest <= limit) gaps.push(nearest);
    });
  });
  gaps.sort((a, b) => a - b);
  const typical = gaps.length ? gaps[Math.floor(gaps.length / 2)] : planWidth * 0.006;
  return Math.min(Math.max(typical * 1.1, planWidth * 0.003), planWidth * 0.012);
}

// The room's name as shown on its level's plan: "Living (Ground Floor)" is "Living" under a Ground Floor heading.
function shownName(outline, heading) {
  const name = String(outline.display_name || outline.name || "");
  // "Dining (Lower Ground Floor)" on the "Lower Ground" plan reads as "Dining": the plan's heading names the floor.
  const match = heading ? name.match(/^(.*\S)\s*\(([^)]+)\)$/) : null;
  if (!match) return name;
  const floor = (text) => text.toLowerCase().replace(/\bfloor\b|\blevel\b/g, "").replace(/\s+/g, " ").trim();
  return floor(match[2]) === floor(heading) ? match[1] : name;
}

// A room left out of the cooling (a garage, a bathroom, a room marked not cooled), so its outline isn't read as cooled.
// Read from the room's state and inclusion on the job plan (job_plan_service._room_state, which weighs the person's
// "Cool it" or "Not a cooled room" over the drawings' kind of room), never from the kind alone: the desk and the
// report draw every room with this one rule (Task 3.4, 17 Dec 2026).
function notCooled(outline, room) {
  return outline.kind !== "refrigeration" && (room?.included === false || room?.cooled === false || ["not_cooled", "left_out"].includes(room?.state));
}

function roomDetail(room, shadeLoads) {
  if (shadeLoads) return room.final_w_m2 == null ? "" : `${fmt(room.final_w_m2, 0)} W/m²`;
  return room.area_m2 == null ? "" : `${fmt(room.area_m2)} m²`;
}

// Letter widths of the bundled Manrope in hundredths of an em, measured in headless Chromium (12 Dec 2026): names at
// weight 700, the area line at 400, both with the page's tabular figures (every digit 0.62 em). "WOMEN" is 3.86 em
// where the old flat 0.58 em a letter gave 2.9. Any other character (an emoji, Chinese) counts as a full em.
const EM_CHARS = " !\"#$%&'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~\u00b2\u00b7\u2013";
const EM_BOLD = new Map([...EM_CHARS].map((ch, index) => [ch, [25,36,47,93,63,90,67,26,45,45,46,57,30,42,30,43,62,62,62,62,62,62,62,62,62,62,34,34,64,75,64,55,91,67,63,74,70,59,52,73,72,28,50,65,53,86,72,75,64,75,66,66,61,72,64,98,66,61,66,42,43,42,68,66,54,58,62,58,62,60,38,62,63,28,29,54,28,90,63,62,62,62,40,54,43,63,55,80,55,56,53,45,30,45,72,41,27,54][index] / 100]));
const EM_REGULAR = new Map([...EM_CHARS].map((ch, index) => [ch, [25,31,39,92,59,90,65,21,43,43,44,58,27,42,25,39,62,62,62,62,62,62,62,62,62,62,30,31,61,75,61,52,90,63,61,72,67,57,50,71,68,23,46,59,51,84,68,72,60,72,63,62,60,70,60,94,61,56,61,41,39,41,67,66,49,56,59,55,59,58,35,59,59,23,25,50,23,85,59,59,59,59,36,53,40,59,51,77,53,53,53,42,25,42,66,40,23,54][index] / 100]));

function textEm(text, widths = EM_BOLD) {
  let em = 0;
  // An accented letter is about as wide as its base letter ("é" as "e").
  for (const ch of String(text)) em += widths.get(ch) ?? widths.get(ch.normalize("NFD")[0]) ?? 1;
  return em;
}

// The top and bottom of a label of `rows` lines centred on the label point, as outlineLabel draws it.
function labelBox(point, size, rows) {
  const top = Number(point[1]) - size * 0.575 * (rows - 1) + size * 0.35 - size * 0.8;
  return [top, top + size * (0.8 + 1.15 * (rows - 1)) + size * 0.25];
}

// How wide a label centred on x can be and stay inside the room from its top to its bottom: no wall may enter the
// label's band. Each wall is cut to the band; one crossing the label's centre line leaves no room at all, any other
// limits the half-width to its distance from the centre. 0 when the centre itself is outside the room.
function roomWidthAround(points, point, [top, bottom]) {
  const [x, y] = point.map(Number);
  let half = Infinity;
  let inside = false;
  points.forEach((a, index) => {
    const b = points[(index + 1) % points.length];
    let [ax, ay, bx, by] = [Number(a[0]), Number(a[1]), Number(b[0]), Number(b[1])];
    if ((ay <= y && by > y) || (by <= y && ay > y)) {
      if (ax + ((y - ay) * (bx - ax)) / (by - ay) > x) inside = !inside;
    }
    if (ay > by) [ax, ay, bx, by] = [bx, by, ax, ay];
    if (by < top || ay > bottom) return;
    const at = (v) => (by === ay ? ax : ax + ((v - ay) * (bx - ax)) / (by - ay));
    const x0 = at(Math.max(ay, top)), x1 = by === ay ? bx : at(Math.min(by, bottom));
    const low = Math.min(x0, x1), high = Math.max(x0, x1);
    half = low <= x && x <= high ? 0 : Math.min(half, high < x ? x - high : low - x);
  });
  return inside ? 2 * half : 0;
}

// A label about 2.6% of the plan's width, smaller in a small room; null when even the smallest size would not fit
// (the room is then listed under the plan instead of crowding it). The area line under the name must fit too: it is
// shortened to the area alone, then left off (the room card and room list still give it), before the name gives way.
function labelSize(outline, name, planWidth, detail = "") {
  const box = boxOf(outline.points);
  const fit = (lines, extra) => {
    const widest = Math.max(1.74, ...lines.map((line) => textEm(line)), textEm(extra, EM_REGULAR) * 0.78);
    const rows = lines.length + (extra ? 1 : 0);
    let size = Math.min(planWidth * 0.026, (box.width * 0.82) / widest, (box.height * 0.26 * 2) / rows);
    // A slanted or tapering room (a wedge-shaped alfresco) is narrower at the label than its box: the label must fit
    // the room's own width across every line it covers, or it would run over the walls (sample house, 15 Dec 2026).
    // A smaller label is shorter too, so it may fit where a larger one doesn't: take the largest size that fits.
    const fits = (value) => widest * value <= roomWidthAround(outline.points, outline.label_point, labelBox(outline.label_point, value, rows)) * 0.92;
    if (outline.label_point && !fits(size)) {
      let low = planWidth * 0.011, high = size;
      if (!fits(low)) return null;
      for (let step = 0; step < 16; step += 1) {
        const middle = (low + high) / 2;
        if (fits(middle)) low = middle; else high = middle;
      }
      size = low;
    }
    return size >= planWidth * 0.011 ? { size, lines, detail: extra } : null;
  };
  const words = name.split(" ");
  // A long name in a narrow room goes on two lines before it gives up its label.
  const split = words.length > 1
    ? words.map((_, index) => [words.slice(0, index + 1).join(" "), words.slice(index + 1).join(" ")]).slice(0, -1)
        .sort((a, b) => Math.max(a[0].length, a[1].length) - Math.max(b[0].length, b[1].length))[0]
    : null;
  const details = [...new Set([detail, detail.split(" · ")[0], ""])];
  const labels = details.map((extra) => fit([name], extra) || (split ? fit(split, extra) : null)).filter(Boolean);
  if (!labels.length) return null;
  // The fullest line wins unless it shrinks the name below three quarters of the size a shorter line allows.
  const largest = Math.max(...labels.map((label) => label.size));
  return labels.find((label) => label.size >= largest * 0.75);
}

function outlineLabel(point, name, label, roomId = "") {
  const [x, y] = point;
  const { size, lines, detail } = label;
  const rows = lines.length + (detail ? 1 : 0);
  const top = y - size * 0.575 * (rows - 1) + size * 0.35;
  const names = lines.map((line, index) => `<tspan class="job-plan-name" x="${x}"${index ? ' dy="1.15em"' : ""}>${escapeHtml(line)}</tspan>`).join("");
  return `<text class="job-plan-label" data-label-for="${escapeHtml(roomId)}" x="${x}" y="${top}" text-anchor="middle" style="font-size:${size.toFixed(1)}px">${names}${detail ? `<tspan class="job-plan-detail" x="${x}" dy="1.15em" style="font-size:${(size * 0.78).toFixed(1)}px">${escapeHtml(detail)}</tspan>` : ""}</text>`;
}

// A numbered dot for a room too small to label; the number is keyed under the plan.
function outlineMarker(point, number, planWidth) {
  const [x, y] = point.map(Number);
  const r = planWidth * 0.011;
  return `<g class="job-plan-marker" aria-hidden="true"><circle cx="${x}" cy="${y}" r="${r.toFixed(1)}"/><text x="${x}" y="${(y + r * 0.38).toFixed(1)}" text-anchor="middle" style="font-size:${(r * 1.1).toFixed(1)}px">${number}</text></g>`;
}

function centreOf(points) {
  const xs = points.map((point) => Number(point[0]));
  const ys = points.map((point) => Number(point[1]));
  return [(Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...ys) + Math.max(...ys)) / 2];
}

// Whether two window marks' printed labels would touch: each label's box from its anchor, with a little room around it.
function labelsOverlap(a, b, fontSize) {
  const box = ({ label: [x, y], anchor, text }) => {
    const width = textEm(text) * fontSize;
    const left = anchor === "start" ? x : anchor === "end" ? x - width : x - width / 2;
    return [left, y - fontSize * 0.6, left + width, y + fontSize * 0.6];
  };
  const [al, at, ar, ab] = box(a), [bl, bt, br, bb] = box(b), pad = fontSize * 0.25;
  return al < br + pad && bl < ar + pad && at < bb + pad && bt < ab + pad;
}

// The architect's drawing under the traced rooms (first-run plan, Task 5.2): shown by default, hidden or shown again
// for every plan at once, and remembered in this browser.
const DRAWING_KEY = "archie.plan.drawing";
function drawingShown() {
  // The page's own choice first: with storage blocked it is the only record of an unticked box.
  const current = globalThis.document?.documentElement?.dataset?.planDrawing;
  if (current) return current !== "off";
  try { return globalThis.localStorage?.getItem(DRAWING_KEY) !== "off"; } catch { return true; }
}
function showDrawing(shown) {
  try { globalThis.localStorage?.setItem(DRAWING_KEY, shown ? "on" : "off"); } catch { /* blocked storage: this page only */ }
  document.documentElement.dataset.planDrawing = shown ? "on" : "off";
  document.querySelectorAll("[data-plan-drawing-toggle]").forEach((box) => { box.checked = shown; });
}
if (typeof document !== "undefined" && document.documentElement && typeof document.addEventListener === "function") {
  let stored = true;
  try { stored = globalThis.localStorage?.getItem(DRAWING_KEY) !== "off"; } catch { /* blocked: shown */ }
  document.documentElement.dataset.planDrawing = stored ? "on" : "off";
  document.addEventListener("change", (event) => {
    if (event.target?.matches?.("[data-plan-drawing-toggle]")) showDrawing(event.target.checked);
  });
}
// The page's full render, when it is in the traces' own pixels; otherwise none.
function pageDrawing(page) {
  const width = Number(page.preview_width_px), height = Number(page.preview_height_px);
  if (!page.preview_url || !page.preview_matches_vector_coordinates || !(width > 0) || !(height > 0)) return "";
  return `<image class="job-plan-drawing" href="${escapeHtml(page.preview_url)}" x="0" y="0" width="${width}" height="${height}" preserveAspectRatio="none" aria-hidden="true"/>`;
}

export function renderPage(plan, page, options = {}) {
  // Largest room first, so a room traced inside a bigger one (a kitchen inside a shop) is drawn on top of it.
  const outlines = (plan.outlines || [])
    .filter((outline) => outline.page === page.page && outline.points?.length >= 3)
    .sort((a, b) => polygonArea(b.points) - polygonArea(a.points));
  const rooms = plan.rooms || [];
  const values = rooms
    .map((room) => Number(room.final_w_m2))
    .filter(Number.isFinite);
  const bounds = options.bounds || pageBounds(page, outlines, options.windows);
  // A sliver (narrower than 600 mm everywhere) is drawn as its numbered marker only (first-run plan, Task 5.2).
  const traced = outlines.filter((outline) => outline.line_style !== "dotted" && !outline.sliver);
  // Sizes are set against the widest floor shown, so labels and walls match from floor to floor.
  const scaleWidth = options.scaleWidth || bounds.width;
  const wall = wallWidth(traced, scaleWidth);
  const patternId = `refrigeration-${page.page}`;
  const heading = page.level_name || outlines.find((outline) => outline.level)?.level || "";
  const unlabelled = [];
  const labels = [];
  const lines = [];
  const seen = new Set();
  let total = 0;
  const roomOf = (outline) => rooms.find((item) => item.room_id === outline.room_id) || outline;
  // Every room's walls first, then every room over them: a wall shared by two rooms reads as one wall.
  const walls = traced
    .map((outline) => `<polygon class="job-plan-wall" points="${outline.points.map((point) => `${point[0]},${point[1]}`).join(" ")}" style="stroke-width:${wall.toFixed(1)}px" aria-hidden="true"/>`)
    .join("");
  // A joined room (pieces the drawing reader split) is labelled once, on its largest piece on this page, with the
  // joined name, area and load; its other pieces carry no label of their own.
  const joined = new Map((plan.joined_rooms || []).map((group) => [group.id, group]));
  const labelHolder = new Map();
  for (const outline of outlines) {
    if (!outline.join_id || !joined.has(outline.join_id)) continue;
    const holder = labelHolder.get(outline.join_id);
    if (!holder || polygonArea(outline.points) > polygonArea(holder.points)) labelHolder.set(outline.join_id, outline);
  }
  const polygons = outlines
    .map((outline) => {
      const group = outline.join_id ? joined.get(outline.join_id) : null;
      const piece = roomOf(outline);
      const room = group ? { ...piece, area_m2: group.area_m2, final_w_m2: group.final_w_m2 } : piece;
      const name = group ? group.name : shownName({ ...room, ...outline }, heading);
      const key = group ? group.id : outline.room_id;
      if (!seen.has(key)) {
        seen.add(key);
        if (Number.isFinite(Number(room.area_m2))) total += Number(room.area_m2);
      }
      const silent = group && labelHolder.get(group.id) !== outline;
      const classes = [
        outline.line_style === "dashed" ? "assumed" : "",
        outline.line_style === "dotted" ? "estimated" : "",
        outline.kind === "refrigeration" ? "refrigeration" : "",
        notCooled(outline, room) ? "not-cooled" : "",
        outline.room_id === options.selectedRoom ? "selected" : "",
        options.askRooms?.has(outline.room_id) ? "ask" : "",
        group ? "joined" : "",
        options.shadeLoads ? "load-shaded" : "",
      ]
        .filter(Boolean)
        .join(" ");
      const fill =
        outline.kind === "refrigeration"
          ? `url(#${patternId})`
          : options.shadeLoads
            ? loadColor(room.final_w_m2, values)
            : "";
      const points = outline.points.map((point) => `${point[0]},${point[1]}`).join(" ");
      const level = outline.level ? `, ${escapeHtml(outline.level)}` : "";
      const detail = [roomDetail(room, options.shadeLoads), notCooled(outline, room) ? "not cooled" : ""].filter(Boolean).join(" · ");
      const size = !silent && !outline.sliver && outline.label_point ? labelSize(outline, name, scaleWidth, detail) : null;
      let marker = "";
      if (!size && !silent) {
        let row = unlabelled.find((item) => item.name === name);
        if (!row) {
          row = { name, detail, number: unlabelled.length + 1 };
          unlabelled.push(row);
        }
        marker = outlineMarker(outline.label_point || centreOf(outline.points), row.number, scaleWidth);
      }
      labels.push(size ? outlineLabel(outline.label_point, name, size, outline.room_id) : marker);
      if (outline.sliver) return "";
      // The room's outline is drawn again in the line layer above every room, so a later room's fill can't hide it.
      const lineClasses = ["job-plan-line", ...classes.split(" ").filter((name) => ["assumed", "estimated", "selected", "ask"].includes(name)).map((name) => `line-${name}`)].join(" ");
      lines.push({ on: /line-(selected|ask)/.test(lineClasses), html: `<polygon class="${lineClasses}" points="${points}" aria-hidden="true"/>` });
      return `<g class="job-plan-room"><polygon class="${classes}" points="${points}"${fill ? ` fill="${fill}" style="fill:${fill}"` : ""} data-room-id="${escapeHtml(outline.room_id)}" ${options.desk ? 'role="button" tabindex="0"' : 'role="img"'} aria-label="${escapeHtml(name)}${level}"/><title>${escapeHtml(name)}${level}${detail ? ` · ${escapeHtml(detail)}` : ""}</title></g>`;
    })
    .join("");
  // Selected and asked rooms last, so their coloured outline is never under a neighbour's line.
  const lineLayer = `<g class="job-plan-lines" aria-hidden="true">${[...lines.filter((line) => !line.on), ...lines.filter((line) => line.on)].map((line) => line.html).join("")}</g>`;
  const fontSize = scaleWidth * 0.022;
  const marks = (options.windows || []).filter(window => window.page === page.page).map(window => {
    let start, end, label, anchor = "middle", wall = null, at = 0;
    if (window.state === "placed") {
      const outline = outlines.find(outline => outline.trace_id === window.trace_id);
      const index = window.edge_index;
      if (!outline || !Number.isInteger(index) || index < 0 || index >= outline.points.length) return "";
      const a = outline.points[index], b = outline.points[(index + 1) % outline.points.length];
      const along = fraction => [Number(a[0]) + (Number(b[0]) - Number(a[0])) * fraction, Number(a[1]) + (Number(b[1]) - Number(a[1])) * fraction];
      // Where the window is on its wall (from its tag and scheduled width); the middle third when that isn't known.
      const span = Array.isArray(window.span) && window.span.length === 2 && window.span.every(Number.isFinite)
        && window.span[0] >= 0 && window.span[1] <= 1 && window.span[0] < window.span[1] ? window.span : [1 / 3, 2 / 3];
      start = along(span[0]); end = along(span[1]);
      wall = `${window.trace_id}|${index}`; at = (span[0] + span[1]) / 2;
      // The mark sits just outside the wall, away from the room, so it never covers the room's own label.
      const mid = along(at), centre = centreOf(outline.points);
      let nx = -(Number(b[1]) - Number(a[1])), ny = Number(b[0]) - Number(a[0]);
      const length = Math.hypot(nx, ny) || 1;
      nx /= length; ny /= length;
      if (nx * (mid[0] - centre[0]) + ny * (mid[1] - centre[1]) < 0) { nx = -nx; ny = -ny; }
      label = [mid[0] + nx * scaleWidth * 0.02, mid[1] + ny * scaleWidth * 0.02];
      anchor = nx > 0.5 ? "start" : nx < -0.5 ? "end" : "middle";
    } else if (window.state === "missing" && window.tag && window.tag.x != null && window.tag.y != null && Number.isFinite(Number(window.tag.x)) && Number.isFinite(Number(window.tag.y))) {
      label = [Number(window.tag.x), Number(window.tag.y)];
      start = [label[0] - scaleWidth * 0.02, label[1]]; end = [label[0] + scaleWidth * 0.02, label[1]];
      label = [label[0], label[1] - scaleWidth * 0.02];
    } else return null;
    return { window, start, end, label, anchor, wall, at, text: String(window.mark) };
  }).filter(Boolean);
  // Two windows close together on one wall (a window beside a glass door) would print their marks over each other:
  // they share one label, "W06 · D04", between their two places (sample house Family, 15 Dec 2026).
  const byWall = new Map();
  for (const mark of marks) if (mark.wall) byWall.set(mark.wall, [...(byWall.get(mark.wall) || []), mark]);
  for (const group of byWall.values()) {
    group.sort((a, b) => a.at - b.at);
    // Each label stands for one or more windows, printed at the middle of their places; a merged label is wider, so
    // it is checked again against its neighbours until no two touch.
    const shown = group.map((mark) => ({ marks: [mark], label: mark.label, anchor: mark.anchor, text: mark.text }));
    for (let index = 0; index + 1 < shown.length;) {
      const [a, b] = [shown[index], shown[index + 1]];
      if (!labelsOverlap(a, b, fontSize)) { index += 1; continue; }
      a.marks.push(...b.marks);
      a.label = [0, 1].map((axis) => a.marks.reduce((sum, mark) => sum + mark.label[axis], 0) / a.marks.length);
      a.text = a.marks.map((mark) => mark.text).join(" · ");
      shown.splice(index + 1, 1);
      index = Math.max(0, index - 1);
    }
    for (const item of shown) item.marks.forEach((mark, index) => {
      if (index) mark.text = "";
      else { mark.label = item.label; mark.text = item.text; }
    });
  }
  const windowMarks = marks.map(({ window, start, end, label, anchor, text }) => `<g class="job-window ${window.state}" data-window-mark="${escapeHtml(window.mark)}" role="img" aria-label="${escapeHtml(window.mark)}: ${window.state === "placed" ? "on the wall" : "not on a wall"}"><line class="${window.state === "placed" ? "win-placed" : "win-missing"}" x1="${start[0]}" y1="${start[1]}" x2="${end[0]}" y2="${end[1]}"/>${text ? `<text class="job-window-label" x="${label[0]}" y="${label[1]}" text-anchor="${anchor}" dominant-baseline="middle" style="font-size:${fontSize.toFixed(1)}px">${escapeHtml(text)}</text>` : ""}</g>`).join("");
  const count = seen.size;
  const summary = `${count} room${count === 1 ? "" : "s"}${total > 0 && !options.shadeLoads ? ` · ${fmt(total)} m²` : ""}`;
  const drawing = pageDrawing(page);
  const toggle = drawing ? `<label class="job-plan-drawing-toggle"><input type="checkbox" data-plan-drawing-toggle${drawingShown() ? " checked" : ""}> Show the drawing</label>` : "";
  const title = `<figcaption><span class="job-plan-level">${escapeHtml(heading || `Plan page ${page.page}`)}</span><span class="job-plan-summary">${escapeHtml(summary)}</span>${toggle}</figcaption>`;
  const small = unlabelled.length
    ? `<p class="job-plan-small"><span>Numbered on the plan:</span> ${unlabelled.map((row) => `<span class="job-plan-chip" data-plan-key="${row.number}"><b class="job-plan-key-num" aria-hidden="true">${row.number}</b>${escapeHtml(row.name)}${row.detail ? ` <small>${escapeHtml(row.detail)}</small>` : ""}</span>`).join(" ")}</p>`
    : "";
  const accessibleName = outlines.map((outline) => shownName(outline, heading)).join(", ");
  return `<figure class="job-plan-page${drawing ? " has-drawing" : ""}" data-page="${escapeHtml(String(page.page))}"${options.hidden ? " hidden" : ""}>${title}<svg class="job-plan" viewBox="${bounds.x} ${bounds.y} ${bounds.width} ${bounds.height}"${options.widthShare && options.widthShare < 0.999 ? ` style="width:${(options.widthShare * 100).toFixed(1)}%"` : ""} role="${options.desk ? "group" : "img"}" aria-label="Plan page ${page.page}${page.title ? `: ${escapeHtml(page.title)}` : ""}${accessibleName ? `, rooms: ${escapeHtml(accessibleName)}` : ""}" xmlns="http://www.w3.org/2000/svg"><defs><pattern id="${patternId}" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><line x1="0" y1="0" x2="0" y2="8" stroke="#9AAAB3" stroke-width="2"/></pattern></defs>${drawing}<g class="job-plan-walls">${walls}</g>${polygons}${lineLayer}${windowMarks}<g class="job-plan-labels">${labels.join("")}</g></svg>${small}</figure>`;
}

export function planSvg(
  plan,
  {
    pageNumber = null,
    selectedRoom = "",
    onSelect = null,
    shadeLoads = false,
    shownPage = null,   // every floor is drawn; all but this one start hidden (the Read page's floor tabs)
  } = {},
) {
  const availablePages = (plan.pages || []).filter((page) =>
    (plan.outlines || []).some(
      (outline) => outline.page === page.page && outline.points?.length >= 3,
    ),
  );
  const pages =
    pageNumber == null
      ? availablePages
      : availablePages.filter((page) => page.page === pageNumber);
  if (!pages.length) {
    return `<p class="job-muted">No room outlines are available yet.</p>`;
  }
  // Floors shown together share one scale: a 27 m² basement is drawn small beside a 220 m² ground floor, not
  // stretched to the same width.
  const bounds = pages.map((page) =>
    pageBounds(page, (plan.outlines || []).filter((outline) => outline.page === page.page && outline.points?.length >= 3)));
  const widest = Math.max(...bounds.map((box) => box.width));
  const markup = `<div class="job-plans">${pages
    .map((page, index) =>
      renderPage(plan, page, { selectedRoom, shadeLoads, hidden: shownPage != null && page.page !== shownPage, bounds: bounds[index], scaleWidth: widest, widthShare: pages.length > 1 ? bounds[index].width / widest : 1 }))
    .join("")}</div>`;
  requestAnimationFrame(() => {
    document.querySelectorAll(".job-plan [data-room-id]").forEach((element) => {
      element.addEventListener("click", () =>
        onSelect?.(element.dataset.roomId),
      );
    });
  });
  return markup;
}

// short: the same four keys in words that fit one row under a narrower plan (the Read page).
export function lineLegend({ short = false } = {}) {
  const assumed = short ? "Assumed, not yet checked" : "Assumed: outline or scale not checked against a printed dimension";
  const estimate = short ? "AI estimate or not traced" : "AI estimate or room not traced";
  return `<div class="job-legend" aria-label="Plan evidence legend"><span><i class="job-key"></i>Measured from the drawing</span><span><i class="job-key dashed"></i>${assumed}</span><span><i class="job-key dotted"></i>${estimate}</span><span><i class="job-key not-cooled"></i>Not cooled</span></div>`;
}

export function roomList(plan) {
  const rooms = plan.rooms || [];
  if (!rooms.length) {
    return `<p class="job-muted">Room names will appear as the drawing set is read.</p>`;
  }
  return `<ul class="job-room-list">${rooms
    .map((room) => {
      const area =
        room.area_m2 == null
          ? "Area not available yet"
          : `${fmt(room.area_m2)} m²`;
      const pages = room.source_pages?.length
        ? `; drawing page${room.source_pages.length === 1 ? "" : "s"} ${room.source_pages.join(", ")}`
        : "";
      const refrigeration =
        room.kind === "refrigeration" ? " · Refrigeration" : "";
      return `<li><strong>${escapeHtml(room.display_name || room.name)}${refrigeration}</strong><small>${area}${pages}</small></li>`;
    })
    .join("")}</ul>`;
}

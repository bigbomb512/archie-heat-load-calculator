import { getJson, sendJson, escapeHtml, navigate } from "./api.js";
// The empty choice names the AI's pick (and its distance from a confirmed site), so "AI selection" is never a mystery.
export function aiOptionLabel(status) {
  if (!status.weather_ai_pick) {
    return status.weather_location
      ? "Use the AI selection"
      : "Use the AI selection (not picked yet)";
  }
  const km = Number.isFinite(status.weather_ai_distance_km)
    ? ` (${status.weather_ai_distance_km} km from the site)`
    : "";
  return `Use the AI selection: ${status.weather_ai_pick}${km}`;
}
export async function renderJobDetails(projectId) {
  const status = await getJson(
    `/api/job-status?project_id=${encodeURIComponent(projectId)}`,
  );
  const weather = (status.weather_locations || [])
    .map(
      (place) =>
        `<option value="${escapeHtml(place)}" ${place === status.weather_location ? "selected" : ""}>${escapeHtml(place)}</option>`,
    )
    .join("");
  const content = `<section class="job-panel"><a class="job-link-button" href="#/job/${encodeURIComponent(projectId)}/${status.stage || "drawings"}">Back to the job</a><h1>Job details</h1><form id="job-details-form"><label class="job-field"><span>Job name</span><input name="name" value="${escapeHtml(status.name || "")}" required></label><label class="job-field"><span>Site address</span><input name="address" value="${escapeHtml(status.address || status.found_site || "")}"></label>${status.dwelling ? "" : `<label class="job-field"><span>Building type</span><input name="building_type" value="${escapeHtml(status.building_type || "")}"></label>`}${status.dwelling ? `<input type="hidden" name="above" value="${escapeHtml(status.above || "")}"><p class="job-note">What is above the rooms: ${escapeHtml(status.above_summary || "worked out from the floor levels once they are read")} (a house's levels decide it).</p>` : `<label class="job-field"><span>What is above the tenancy?</span><select name="above"><option value="">Not identified</option><option value="roof" ${status.above === "roof" ? "selected" : ""}>The roof</option><option value="floor" ${status.above === "floor" ? "selected" : ""}>Another floor or tenancy</option><option value="not_sure" ${status.above === "not_sure" ? "selected" : ""}>Not sure</option></select></label>`}${weather ? `<label class="job-field"><span>Weather location</span><select name="weather_location"><option value="">${escapeHtml(aiOptionLabel(status))}</option>${weather}</select></label>${status.weather_ai_pick && status.weather_ai_why ? `<p class="job-note">Why the AI picked ${escapeHtml(status.weather_ai_pick)}: ${escapeHtml(status.weather_ai_why)}</p>` : ""}${status.weather_ai_far ? `<p class="job-note">${escapeHtml(status.weather_ai_pick)} is more than 50 km from the site; check it suits the site's climate.</p>` : ""}` : `<p class="job-note">${status.weather_ai_pick ? `Picked by the AI: ${escapeHtml(status.weather_ai_pick)}${status.weather_ai_why ? ` (${escapeHtml(status.weather_ai_why)})` : ""}` : "Weather location has not been identified yet."}</p>`}<button class="job-button">Save details</button><p class="job-note" id="job-details-message" role="status"></p></form></section>`;
  return {
    status,
    content,
    statusLine:
      "Update the project details used with its drawings and weather data.",
    bind: () =>
      document
        .querySelector("#job-details-form")
        ?.addEventListener("submit", async (event) => {
          event.preventDefault();
          const form = event.currentTarget,
            button = form.querySelector("button");
          button.disabled = true;
          try {
            await sendJson("/api/job-setup", {
              project_id: projectId,
              name: form.elements.name.value,
              address: form.elements.address.value,
              // A house has no building type field (it never decides the house verdict), so none is sent.
              ...(form.elements.building_type ? { building_type: form.elements.building_type.value } : {}),
              above: form.elements.above.value,
              weather_location: form.elements.weather_location?.value || "",
              edited_by: "Job workspace",
            });
            document.querySelector("#job-details-message").textContent =
              "Saved.";
            setTimeout(
              () => navigate(projectId, status.stage || "drawings"),
              500,
            );
          } catch (error) {
            document.querySelector("#job-details-message").textContent =
              `Could not save: ${error.message}`;
            button.disabled = false;
          }
        }),
  };
}

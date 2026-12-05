// If the app can't start (a script file failed to load, e.g. the server restarted mid-load), say so with a way out
// instead of leaving a blank page (2026-11-29). app.js sets window.archieStarted once its modules have loaded.
(function () {
  function fail(reason) {
    if (window.archieStarted) return;
    var app = document.getElementById("jobApp");
    if (!app) return;
    app.innerHTML = '<main class="job-main" data-boot-failed><section class="job-panel" role="alert"><h1>Archie couldn\'t load</h1>' +
      '<p></p><button type="button" class="job-button">Reload</button></section></main>';
    app.querySelector("p").textContent = reason + " Check the Archie server is running, then reload.";
    app.querySelector("button").addEventListener("click", function () { location.reload(); });
  }
  window.addEventListener("error", function (event) {
    var target = event.target;
    if (target && target.tagName === "SCRIPT") fail("A part of the app didn't load (" + (target.src || "script") + ").");
  }, true);
  window.addEventListener("unhandledrejection", function (event) {
    if (!window.archieStarted) fail("The app stopped while starting: " + ((event.reason && event.reason.message) || event.reason) + ".");
  });
  setTimeout(function () { fail("The app didn't start within 20 seconds."); }, 20000);
})();

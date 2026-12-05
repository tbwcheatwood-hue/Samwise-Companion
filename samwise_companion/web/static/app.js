/* Samwise Companion by Kayock — progressive enhancement only.
   The core workflow (navigate, read, form submit, follow redirects, retrieve
   results) works with JavaScript disabled. This file adds two conveniences:
   1. The JSON POST experiment (lab section 4): intercepts the form and posts
      real JSON with the X-CSRF-Token header, printing the raw response.
   2. Live job polling on /tasks/{id}: replaces meta-refresh when available.
   No frameworks, no external requests. */
(function () {
  "use strict";

  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  }

  /* ------------------------------------------------ JSON POST experiment */
  var jsonForm = document.getElementById("json-post-form");
  var jsonOut = document.getElementById("json-post-result");
  if (jsonForm && jsonOut) {
    jsonForm.addEventListener("submit", function (event) {
      event.preventDefault();
      var field = document.getElementById("json-post-message");
      var message = field ? field.value : "";
      jsonOut.className = "output";
      jsonOut.textContent = "POSTing JSON to /lab/json-post …";
      fetch("/lab/json-post", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken()
        },
        credentials: "same-origin",
        body: JSON.stringify({ message: message })
      })
        .then(function (response) {
          return response.text().then(function (text) {
            return { status: response.status, text: text };
          });
        })
        .then(function (result) {
          jsonOut.textContent =
            "HTTP " + result.status + "\n\n" + result.text;
          jsonOut.className = "output " + (result.status === 200 ? "is-ok" : "is-error");
        })
        .catch(function (error) {
          jsonOut.className = "output is-error";
          jsonOut.textContent = "Request failed: " + String(error);
        });
    });
  }

  /* ------------------------------------------------- live job polling */
  var stateBadge = document.querySelector("[data-testid='job-state'] .badge");
  var pollable = stateBadge && document.querySelector(".lede a[href^='/api/jobs/']");
  if (pollable) {
    var jobUrl = pollable.getAttribute("href");
    var activeStates = ["queued", "running", "pending-approval"];
    var refreshMeta = document.querySelector("meta[http-equiv='refresh']");
    var poll = function () {
      fetch(jobUrl, { credentials: "same-origin", headers: { "Accept": "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data || !data.job) return;
          var state = data.job.state;
          if (activeStates.indexOf(state) === -1) {
            if (refreshMeta) refreshMeta.remove();
            window.location.reload(); // one final reload for server-rendered truth
            return;
          }
        })
        .catch(function () { /* meta-refresh keeps working as the fallback */ });
    };
    if (refreshMeta) {
      setInterval(poll, 2000);
    }
  }
})();

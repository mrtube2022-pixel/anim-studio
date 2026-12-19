(function () {
  var BASE_URL = "http://127.0.0.1:8765";
  var POLL_MS = 1500;
  var inFlight = false;

  var connBadge = document.getElementById("connBadge");
  var projectInfo = document.getElementById("projectInfo");
  var statusLog = document.getElementById("statusLog");
  var latestBtn = document.getElementById("latestBtn");

  function setStatus(text) {
    if (statusLog) {
      statusLog.textContent = text;
    }
  }

  function setBadge(connected, text) {
    if (!connBadge) return;
    connBadge.className = "badge " + (connected ? "ok" : "");
    connBadge.textContent = text;
  }

  function evalJSX(script, cb) {
    try {
      if (window.__adobe_cep__ && typeof window.__adobe_cep__.evalScript === "function") {
        window.__adobe_cep__.evalScript(script, function (res) {
          if (cb) cb(res || "");
        });
        return;
      }
      if (cb) cb("ERR|CEP bridge unavailable");
    } catch (e) {
      if (cb) cb("ERR|" + String(e));
    }
  }

  function getProjectName(cb) {
    evalJSX("araPing()", function (res) {
      var bridgeOk = !(typeof res === "string" && res.indexOf("ERR|CEP bridge unavailable") === 0);
      var proj = "";
      if (typeof res === "string" && res.indexOf("OK|") === 0) {
        proj = res.slice(3);
      }
      if (projectInfo) {
        projectInfo.textContent = "پروژه فعال: " + (proj || "بدون پروژه باز");
      }
      cb(proj, bridgeOk);
    });
  }

  function postAck(jobId, ok, message) {
    return fetch(BASE_URL + "/api/premiere/ack/" + encodeURIComponent(jobId), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ok: Boolean(ok), message: message || "" }),
    }).catch(function () {});
  }

  function runImportJob(job) {
    if (!job || !job.xml_path || inFlight) return;
    inFlight = true;
    if (latestBtn) latestBtn.disabled = true;
    setStatus("در حال چیدمان «" + (job.episode_name || job.xml_path) + "» روی تایم‌لاین...");

    var script =
      "araImportXml(" +
      JSON.stringify(job.xml_path) +
      "," +
      JSON.stringify(job.prproj_path || "") +
      "," +
      JSON.stringify(job.episode_name || "") +
      ")";

    evalJSX(script, function (res) {
      var isOk = typeof res === "string" && res.indexOf("OK|") === 0;
      var detail = typeof res === "string" ? res.replace(/^(OK|ERR)\|/, "") : "پاسخ نامعتبر از ExtendScript";
      if (isOk) {
        setStatus("تایم‌لاین «" + detail + "» با موفقیت روی ریل باز شد.");
      } else {
        setStatus("خطا در ایمپورت XML: " + detail);
      }
      postAck(job.id, isOk, detail).then(function () {
        inFlight = false;
        if (latestBtn) latestBtn.disabled = false;
      });
    });
  }

  function runClipActionJob(job) {
    if (!job || !job.video_path || inFlight) return;
    inFlight = true;
    if (latestBtn) latestBtn.disabled = true;
    var actLabel = job.action === "add" ? "افزودن" : "جایگزینی";
    setStatus("در حال " + actLabel + " ویدیوی پلان " + (job.plan_number || "") + " روی تایم‌لاین...");

    var startVal = job.start_sec !== null && job.start_sec !== undefined ? Number(job.start_sec) : null;
    var endVal = job.end_sec !== null && job.end_sec !== undefined ? Number(job.end_sec) : null;
    var script =
      "araApplyVideoClip(" +
      JSON.stringify(job.video_path) +
      "," +
      JSON.stringify(Number(job.plan_number || 0)) +
      "," +
      JSON.stringify(job.action || "replace") +
      "," +
      JSON.stringify(startVal) +
      "," +
      JSON.stringify(endVal) +
      ")";

    evalJSX(script, function (res) {
      var isOk = typeof res === "string" && res.indexOf("OK|") === 0;
      var detail = typeof res === "string" ? res.replace(/^(OK|ERR)\|/, "") : "پاسخ نامعتبر از ExtendScript";
      if (isOk) {
        setStatus("ویدیو با موفقیت روی تایم‌لاین اعمال شد: " + detail);
      } else {
        setStatus("خطا در اعمال ویدیو: " + detail);
      }
      postAck(job.id, isOk, detail).then(function () {
        inFlight = false;
        if (latestBtn) latestBtn.disabled = false;
      });
    });
  }

  function dispatchJob(job) {
    if (!job || inFlight) return;
    if (job.type === "clip_action") {
      runClipActionJob(job);
    } else if (job.xml_path) {
      runImportJob(job);
    }
  }

  function pollPending() {
    if (inFlight) return;
    getProjectName(function (projName, bridgeOk) {
      if (!bridgeOk) return;
      var url = BASE_URL + "/api/premiere/pending?project=" + encodeURIComponent(projName || "");
      fetch(url, { cache: "no-store" })
        .then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        })
        .then(function (data) {
          setBadge(true, "متصل به ARA AGENT ✓");
          if (data && data.job) {
            dispatchJob(data.job);
          }
        })
        .catch(function () {
          setBadge(false, "در انتظار اجرای ARA AGENT...");
        });
    });
  }

  if (latestBtn) {
    latestBtn.addEventListener("click", function () {
      if (inFlight) return;
      getProjectName(function (projName) {
        var url = BASE_URL + "/api/premiere/latest?project=" + encodeURIComponent(projName || "");
        fetch(url, { cache: "no-store" })
          .then(function (r) {
            if (!r.ok) throw new Error("HTTP " + r.status);
            return r.json();
          })
          .then(function (data) {
            setBadge(true, "متصل به ARA AGENT ✓");
            if (data && data.job) {
              dispatchJob(data.job);
            } else {
              setStatus("هنوز تایم‌لاینی از ARA AGENT ارسال نشده است.");
            }
          })
          .catch(function (err) {
            setBadge(false, "در انتظار اجرای ARA AGENT...");
            setStatus("ارتباط با سرور ARA AGENT برقرار نشد: " + err.message);
          });
      });
    });
  }

  pollPending();
  setInterval(pollPending, POLL_MS);
})();

// Arbiter UI helper. Every write goes through the JSON API with fetch().
(function () {
  "use strict";

  function localize(root) {
    (root || document).querySelectorAll("time[datetime]").forEach(function (t) {
      var d = new Date(t.getAttribute("datetime"));
      if (isNaN(d)) return;
      t.textContent = d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
      t.title = t.getAttribute("datetime") + " (UTC)";
    });
  }

  async function api(method, url, body) {
    var opts = { method: method, headers: { Accept: "application/json" }, credentials: "same-origin" };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    var res = await fetch(url, opts);
    var data = null;
    var text = await res.text();
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = { raw: text }; }
    if (!res.ok) {
      var msg = (data && data.error && data.error.message) || (data && data.detail && JSON.stringify(data.detail)) || res.statusText;
      var err = new Error(msg);
      err.status = res.status;
      throw err;
    }
    return data;
  }
  window.arbiterApi = api;

  function setPath(obj, path, value) {
    var parts = path.split(".");
    var cur = obj;
    for (var i = 0; i < parts.length - 1; i++) {
      cur[parts[i]] = cur[parts[i]] || {};
      cur = cur[parts[i]];
    }
    cur[parts[parts.length - 1]] = value;
  }

  function collect(form) {
    var out = {};
    form.querySelectorAll("[name]").forEach(function (el) {
      if (el.disabled) return;
      var name = el.name, type = el.dataset.type || el.type, v;
      if (el.type === "checkbox") {
        if (el.dataset.list) { // checkbox group -> array
          var arr = out.__lists = out.__lists || {};
          arr[name] = arr[name] || [];
          if (el.checked) arr[name].push(el.value);
          return;
        }
        v = el.checked;
      } else if (el.tagName === "SELECT" && el.multiple) {
        v = Array.from(el.selectedOptions).map(function (o) { return o.value; });
      } else if (type === "number" || type === "range") {
        if (el.value === "") return;
        v = Number(el.value);
      } else if (type === "datetime-local" || type === "datetime") {
        if (el.value === "") { if (el.dataset.nullable) v = null; else return; }
        else v = new Date(el.value).toISOString();
      } else if (type === "list") {
        v = el.value.split(/[\n,]/).map(function (s) { return s.trim(); }).filter(Boolean);
      } else if (type === "json") {
        v = el.value ? JSON.parse(el.value) : null;
      } else {
        v = el.value;
        if (v === "" && el.dataset.omitEmpty !== undefined) return;
      }
      setPath(out, name, v);
    });
    if (out.__lists) { Object.keys(out.__lists).forEach(function (k) { setPath(out, k, out.__lists[k]); }); delete out.__lists; }
    return out;
  }

  function fill(template, data) {
    return template.replace(/\{(\w+)\}/g, function (_, k) { return data && data[k] !== undefined ? data[k] : ""; });
  }

  document.addEventListener("submit", async function (ev) {
    var form = ev.target;
    if (!form.dataset.api) return;
    ev.preventDefault();
    var errBox = form.querySelector(".form-error");
    if (errBox) errBox.textContent = "";
    if (form.dataset.confirm && !confirm(form.dataset.confirm)) return;
    var btn = form.querySelector("button[type=submit],button:not([type])");
    if (btn) btn.disabled = true;
    try {
      var body = collect(form);
      if (form.dataset.transform && window[form.dataset.transform]) body = window[form.dataset.transform](body, form);
      var data = await api(form.dataset.method || "POST", fill(form.dataset.api, body), body);
      if (form.dataset.show) {
        var target = document.querySelector(form.dataset.show);
        if (target) { target.hidden = false; target.querySelector("[data-fill]") && target.querySelectorAll("[data-fill]").forEach(function (el) { var v = data[el.dataset.fill]; if (el.tagName === "INPUT") el.value = v; else el.textContent = v; }); }
      }
      if (form.dataset.redirect) location.href = fill(form.dataset.redirect, data);
      else if (form.dataset.ok) { if (errBox) { errBox.className = "form-ok"; errBox.textContent = form.dataset.ok; } }
      else if (!form.dataset.show) location.reload();
    } catch (e) {
      if (errBox) { errBox.className = "form-error"; errBox.textContent = e.message + (e.status ? " (" + e.status + ")" : ""); }
      else alert(e.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  document.addEventListener("click", async function (ev) {
    var el = ev.target.closest("[data-action]");
    if (el) {
      ev.preventDefault();
      if (el.dataset.confirm && !confirm(el.dataset.confirm)) return;
      var parts = el.dataset.action.split(" ");
      el.disabled = true;
      try {
        var data = await api(parts[0], parts[1], el.dataset.body ? JSON.parse(el.dataset.body) : (parts[0] === "GET" ? undefined : {}));
        if (el.dataset.redirect) location.href = fill(el.dataset.redirect, data); else location.reload();
      } catch (e) { alert(e.message); el.disabled = false; }
      return;
    }
    var copy = ev.target.closest("[data-copy]");
    if (copy) {
      var src = document.querySelector(copy.dataset.copy);
      if (src && navigator.clipboard) navigator.clipboard.writeText(src.value || src.textContent);
      copy.textContent = "Copied";
    }
  });

  // Live regions: re-fetch this page and swap the element with the same id.
  function live() {
    document.querySelectorAll("[data-live]").forEach(function (el) {
      var ms = Number(el.dataset.live) || 5000;
      setInterval(async function () {
        try {
          var res = await fetch(location.href, { credentials: "same-origin" });
          var doc = new DOMParser().parseFromString(await res.text(), "text/html");
          var fresh = doc.getElementById(el.id);
          if (fresh) { el.innerHTML = fresh.innerHTML; localize(el); }
        } catch (e) { /* offline or server restarting: keep the old view */ }
      }, ms);
    });
  }

  function announce() {
    // form messages are announced by screen readers when they change
    document.querySelectorAll(".form-error").forEach(function (el) { el.setAttribute("aria-live", "polite"); });
  }

  // Behaviour that used to live in inline handler attributes; the CSP now refuses those.
  // Delegated, so it keeps working inside regions that live() re-renders.
  document.addEventListener("change", function (ev) {
    var el = ev.target;
    if (el && el.matches && el.matches("select[data-autosubmit]") && el.form) el.form.submit();
  });
  document.addEventListener("click", function (ev) {
    var el = ev.target && ev.target.closest ? ev.target.closest("[data-print]") : null;
    if (el) { ev.preventDefault(); window.print(); }
  });

  document.addEventListener("DOMContentLoaded", function () { localize(); live(); announce(); });
})();

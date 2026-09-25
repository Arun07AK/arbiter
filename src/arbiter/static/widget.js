// Embeddable gallery: <div data-arbiter-gallery="EVENT_ID"></div><script src="https://your-arbiter/static/widget.js"></script>
(function () {
  var s = document.currentScript;
  var base = s ? new URL(s.src).origin : "";
  document.querySelectorAll("[data-arbiter-gallery]").forEach(function (el) {
    var f = document.createElement("iframe");
    f.src = base + "/embed/" + encodeURIComponent(el.getAttribute("data-arbiter-gallery"));
    f.style.cssText = "width:100%;border:0;min-height:" + (el.getAttribute("data-height") || "600") + "px";
    f.loading = "lazy";
    f.title = "Hackathon gallery";
    el.appendChild(f);
  });
})();

(function () {
  "use strict";
  var root = document.documentElement;
  var reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  var bar = document.getElementById("progress");
  var top = document.querySelector(".topbar");
  var media = document.getElementById("bannerMedia");
  var banner = document.getElementById("campus");

  // theme toggle
  var themeBtn = document.getElementById("theme");
  if (themeBtn) themeBtn.addEventListener("click", function () {
    var dark = root.dataset.theme === "dark" ||
      (!root.dataset.theme && matchMedia("(prefers-color-scheme: dark)").matches);
    root.dataset.theme = dark ? "light" : "dark";
    try { localStorage.setItem("askotago-theme", root.dataset.theme); } catch (e) {}
  });

  // scroll progress bar, header shadow, banner parallax (one rAF per frame)
  var ticking = false;
  function onScroll() {
    if (ticking) return; ticking = true;
    requestAnimationFrame(function () {
      var y = window.scrollY, max = root.scrollHeight - innerHeight;
      if (bar && !reduce) bar.style.transform = "scaleX(" + (max > 0 ? y / max : 0) + ")";
      if (top) top.classList.toggle("scrolled", y > 8);
      if (media && banner && !reduce) {
        var r = banner.getBoundingClientRect();
        if (r.bottom > 0 && r.top < innerHeight) {
          var p = (r.top + r.height / 2 - innerHeight / 2) / innerHeight; // -1..1
          media.style.transform = "translateY(" + (p * -36).toFixed(1) + "px)";
        }
      }
      ticking = false;
    });
  }
  addEventListener("scroll", onScroll, { passive: true }); onScroll();

  // count-up numbers
  function countUp(node) {
    var end = parseInt(node.getAttribute("data-count"), 10);
    if (isNaN(end) || reduce) return;
    var start = performance.now(), dur = 1100;
    function frame(now) {
      var t = Math.min(1, (now - start) / dur), e = 1 - Math.pow(1 - t, 3);
      node.textContent = Math.round(end * e);
      if (t < 1) requestAnimationFrame(frame);
    }
    node.textContent = "0"; requestAnimationFrame(frame);
  }

  if (reduce || !("IntersectionObserver" in window)) {
    Array.prototype.forEach.call(document.querySelectorAll("[data-reveal]"), function (n) { n.classList.add("is-in"); });
    return;
  }

  // stagger children of [data-stagger]
  Array.prototype.forEach.call(document.querySelectorAll("[data-stagger]"), function (group) {
    Array.prototype.forEach.call(group.children, function (child, i) {
      child.setAttribute("data-reveal", ""); child.style.setProperty("--i", Math.min(i, 8));
    });
  });

  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (entry) {
      if (!entry.isIntersecting) return;
      var node = entry.target; node.classList.add("is-in"); io.unobserve(node);
      Array.prototype.forEach.call(node.querySelectorAll("[data-count]"), countUp);
      if (node.hasAttribute("data-count")) countUp(node);
    });
  }, { threshold: 0.15, rootMargin: "0px 0px -6% 0px" });

  Array.prototype.forEach.call(document.querySelectorAll("[data-reveal]"), function (n) { io.observe(n); });
  // hero numbers count up once on load
  Array.prototype.forEach.call(document.querySelectorAll(".arch [data-count]"), function (n) { setTimeout(function () { countUp(n); }, 500); });
})();

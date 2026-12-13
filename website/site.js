(function () {
  var page = document.body.dataset.page;
  document.querySelectorAll("nav.side a").forEach(function (a) { if (a.dataset.slug === page) a.classList.add("cur"); });
  document.getElementById("theme").onclick = function () {
    var t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = t; localStorage.setItem("theme", t);
  };
  document.querySelectorAll("pre .copy").forEach(function (b) {
    b.onclick = function () {
      navigator.clipboard.writeText(b.nextElementSibling.innerText);
      b.textContent = "copied"; setTimeout(function () { b.textContent = "copy"; }, 1200);
    };
  });
  var input = document.getElementById("search"), box = document.getElementById("results"), sel = -1;
  function run() {
    var q = input.value.trim().toLowerCase();
    if (!q) { box.style.display = "none"; return; }
    var words = q.split(/\s+/), hits = [];
    (window.SEARCH_INDEX || []).forEach(function (e) {
      var hay = (e.title + " " + e.section + " " + (e.text || "")).toLowerCase(), score = 0;
      for (var i = 0; i < words.length; i++) {
        if (hay.indexOf(words[i]) < 0) return;
        if (e.section.toLowerCase().indexOf(words[i]) >= 0) score += 5;
        if (e.title.toLowerCase().indexOf(words[i]) >= 0) score += 2;
      }
      hits.push([score + (e.section ? 1 : 0), e]);
    });
    hits.sort(function (a, b) { return b[0] - a[0]; });
    box.innerHTML = hits.slice(0, 12).map(function (h) {
      var e = h[1], href = e.page + ".html" + (e.id ? "#" + e.id : "");
      return '<a href="' + href + '">' + (e.section || e.title) + ' <small>' + e.title + '</small></a>';
    }).join("") || '<a>No results</a>';
    box.style.display = "block"; sel = -1;
  }
  input.addEventListener("input", run);
  input.addEventListener("keydown", function (ev) {
    var links = box.querySelectorAll("a[href]");
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      sel = Math.max(0, Math.min(links.length - 1, sel + (ev.key === "ArrowDown" ? 1 : -1)));
      links.forEach(function (l, i) { l.classList.toggle("sel", i === sel); }); ev.preventDefault();
    } else if (ev.key === "Enter" && links.length) { location.href = links[Math.max(sel, 0)].getAttribute("href"); }
    else if (ev.key === "Escape") { box.style.display = "none"; input.blur(); }
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "/" && document.activeElement !== input) { ev.preventDefault(); input.focus(); }
  });
  document.addEventListener("click", function (ev) { if (!box.contains(ev.target) && ev.target !== input) box.style.display = "none"; });
})();

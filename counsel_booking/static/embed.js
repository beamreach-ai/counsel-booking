// Embed a booking page: <script src="https://book.yourfirm.com/static/embed.js" data-type="first-consultation"></script>
(function () {
  const s = document.currentScript, base = new URL(s.src).origin, slug = s.dataset.type || "";
  const f = document.createElement("iframe");
  f.src = base + "/" + encodeURIComponent(slug); f.title = "Book a meeting"; f.loading = "lazy";
  f.style.cssText = "width:100%;min-height:680px;border:0;border-radius:12px";
  s.parentNode.insertBefore(f, s.nextSibling);
})();

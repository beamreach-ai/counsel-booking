// Ask before destructive admin actions; the message says what goes and what stays.
document.querySelectorAll("form[data-ask]").forEach((f) => f.addEventListener("submit", (e) => { if (!confirm(f.dataset.ask)) e.preventDefault(); }));

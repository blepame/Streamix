"use strict";

/* Подключается первым: сбой на телефоне виден на экране и попадает в журнал программы. */
function report(text) {
  const box = document.getElementById("status");
  document.getElementById("status-text").textContent = `Ошибка на телефоне: ${text}`;
  box.hidden = false;
  fetch("/api/log", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Streamix": "1" },
    body: JSON.stringify({ text: `${text} | ${navigator.userAgent}` }),
  }).catch(() => {});
}
addEventListener("error", event => report(
  `${event.message || "не загрузилось"} ${event.filename || event.target?.src || ""}:${event.lineno || ""}`), true);
addEventListener("unhandledrejection", event => report(String(event.reason?.stack || event.reason)));

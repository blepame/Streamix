"use strict";

const PAGE = 24;          // столько карточек рисуется за раз
const SYNC_MS = 8000;     // как часто сверяться с компьютером
const $ = id => document.getElementById(id);

let clips = [];
let reasonNames = {};
let snapshot = "";        // последний ответ компьютера: без изменений список не перерисовывается
let shown = PAGE;
let build = "";           // версия страницы у программы на компьютере
let sorting = "new";
const seen = new Set();   // появление анимируется только у новых карточек
let selecting = false;
const chosen = new Set();
let opened = null;        // id клипа в плеере
let following = false;    // идёт отправка в TikTok, следим за ней

const PATHS = {
  yes: "M5 13l4 4L19 7",
  no: "M6 6l12 12M18 6L6 18",
};

function icon(name) {
  const space = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(space, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  const path = document.createElementNS(space, "path");
  path.setAttribute("d", PATHS[name]);
  svg.append(path);
  return svg;
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Streamix": "1" },
    body: JSON.stringify(body),
  };
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("Нет связи с компьютером. Запущен ли Streamix и та же ли это сеть Wi-Fi?");
  }
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && path !== "/api/pair") showPair();
  if (!response.ok) throw new Error(data.error || "Не получилось.");
  return data;
}

let statusTimer;
function status(message, keep = false, percent = null) {
  clearTimeout(statusTimer);
  $("status").hidden = !message;
  $("status-text").textContent = message;
  $("progress").hidden = percent === null;
  if (percent !== null) $("progress").value = percent;
  if (message && !keep) statusTimer = setTimeout(() => { $("status").hidden = true; }, 5000);
}

/* Вопрос снизу экрана. build(body) наполняет его и возвращает функцию, читающую ответ. */
function ask(title, ok, build = () => () => true) {
  const body = $("ask-body");
  body.replaceChildren();
  const read = build(body);
  $("ask-title").textContent = title;
  $("ask-ok").textContent = ok;
  $("ask").hidden = false;
  return new Promise(resolve => {
    const finish = value => { $("ask").hidden = true; resolve(value); };
    $("ask-form").onsubmit = event => { event.preventDefault(); finish(read()); };
    $("ask-cancel").onclick = () => finish(null);
  });
}

function choice(body, type, name, value, text, checked) {
  const row = element("label");
  const input = element("input");
  Object.assign(input, { type, name, value, checked });
  row.append(input, element("span", "", text));
  body.append(row);
  return input;
}

/* --- подключение --- */

function showPair() {
  // Отключённый телефон не должен оставить на экране ни клипов, ни открытых окон.
  if (snapshot) $("pair-error").textContent = "Компьютер отключил этот телефон.";
  if (opened !== null) closePlayer();
  if (typeof closeEditor === "function") closeEditor();
  if (!$("ask").hidden) $("ask-cancel").click();
  snapshot = "";
  clips = [];
  chosen.clear();
  selecting = false;
  $("select").classList.remove("on");
  $("grid").replaceChildren();
  status("");
  $("library").hidden = true;
  $("bar").hidden = true;
  $("pair").hidden = false;
}

$("pair-form").onsubmit = async event => {
  event.preventDefault();
  const name = /iPhone|iPad/.test(navigator.userAgent) ? "iPhone"
    : /Android/.test(navigator.userAgent) ? "Android" : "Браузер";
  try {
    await api("/api/pair", { code: $("code").value.replace(/\s/g, ""), name });
    $("code").value = "";
    $("pair-error").textContent = "";
    await sync();
  } catch (error) {
    $("pair-error").textContent = error.message;
  }
};

/* --- список --- */

async function sync() {
  const data = await api("/api/clips");
  // программу обновили, а открыта прежняя страница: без перезагрузки новые кнопки молчат
  if (build && data.build !== build) return location.reload();
  build = data.build;
  $("pair").hidden = true;
  $("library").hidden = false;
  const text = JSON.stringify(data);
  if (text === snapshot) return;
  snapshot = text;
  clips = data.clips;
  reasonNames = data.reasons;
  const ids = new Set(clips.map(clip => clip.id));
  for (const id of chosen) if (!ids.has(id)) chosen.delete(id);
  if (opened !== null && !ids.has(opened)) closePlayer();
  render();
}

function visible() {
  const wanted = $("search").value.trim().toLowerCase();
  const order = sorting;
  const list = clips.filter(c => !wanted
    || `${c.title} ${c.streamer} ${c.date}`.toLowerCase().includes(wanted));
  const age = (a, b) => a.date.localeCompare(b.date) || a.created.localeCompare(b.created) || a.id - b.id;
  const sorts = {
    new: (a, b) => age(b, a), old: age,
    best: (a, b) => b.score - a.score || b.id - a.id,
    worst: (a, b) => a.score - b.score || a.id - b.id,
  };
  return list.sort(sorts[order]);
}

function mark(button, clip, liked, word) {
  button.replaceChildren(icon(liked ? "yes" : "no"), word);
  button.className = clip.liked === liked ? (liked ? "yes" : "no") : "";
}

function card(clip) {
  const node = element("article", "card" + (chosen.has(clip.id) ? " chosen" : ""));
  if (!seen.has(clip.id)) {
    seen.add(clip.id);
    node.classList.add("new");
  }
  const picture = element("div", "picture");
  const thumb = element("img", "thumb");
  thumb.loading = "lazy";
  thumb.alt = "";
  thumb.src = `/thumb/${clip.id}?v=${clip.version}`;
  picture.append(thumb, element("span", "badge " + clip.level,
    clip.ai === null ? `${clip.category} · ${clip.score}` : `${clip.score} · ИИ ${clip.ai}`));
  if (chosen.has(clip.id)) picture.append(tick());
  const buttons = element("div", "row grow");
  const yes = element("button"), no = element("button");
  mark(yes, clip, true, "Да");
  mark(no, clip, false, "Нет");
  yes.onclick = event => { event.stopPropagation(); rate([clip.id], true); };
  no.onclick = event => { event.stopPropagation(); rate([clip.id], false); };
  buttons.append(yes, no);
  const about = element("div", "about");
  about.append(element("div", "line", clip.title),
    element("div", "line muted small", `${clip.streamer} · ${clip.date}`),
    element("div", "muted small",
      `${Math.round(clip.duration)} с · ${(clip.size / 1048576).toFixed(1)} МБ`),
    buttons);
  node.append(picture, about);
  node.onclick = () => {
    if (!selecting) return openPlayer(clip.id);
    if (!chosen.delete(clip.id)) chosen.add(clip.id);
    node.classList.toggle("chosen", chosen.has(clip.id));
    picture.querySelector(".tick")?.remove();
    if (chosen.has(clip.id)) picture.append(tick());
    showBar();
  };
  return node;
}

function tick() {
  const node = element("span", "tick");
  node.append(icon("yes"));
  return node;
}

function render() {
  const list = visible();
  $("grid").replaceChildren(...list.slice(0, shown).map(card));
  $("more").hidden = list.length <= shown;
  $("empty").hidden = list.length > 0;
  $("empty").textContent = clips.length ? "По этому поиску ничего не нашлось." : "Клипов пока нет.";
  showBar();
  if (opened !== null) showPlayerButtons();
}

function showBar() {
  $("bar").hidden = !selecting || $("library").hidden;
  $("count").textContent = `Выбрано: ${chosen.size}`;
  for (const button of $("bar").querySelectorAll("button")) button.disabled = !chosen.size;
}

$("search").oninput = () => { shown = PAGE; render(); };
for (const button of $("sort").children) {
  button.onclick = () => {
    for (const other of $("sort").children) other.classList.toggle("on", other === button);
    sorting = button.dataset.sort;
    shown = PAGE;
    seen.clear();
    render();
  };
}
$("more").onclick = () => { shown += PAGE; render(); };
$("select").onclick = () => {
  selecting = !selecting;
  chosen.clear();
  $("select").classList.toggle("on", selecting);
  render();
};
for (const button of $("bar").querySelectorAll("button")) {
  button.onclick = async () => {
    const ids = [...chosen];
    const action = button.dataset.many;
    const done = action === "delete" ? await remove(ids) : await rate(ids, action === "yes");
    if (done) $("select").click();
  };
}

/* --- действия --- */

async function act(path, body) {
  try {
    await api(path, body);
    await sync();
    return true;
  } catch (error) {
    status(error.message);
    return false;
  }
}

async function rate(ids, liked) {
  let reasons = [];
  if (!liked) {
    const before = ids.length === 1 ? clips.find(c => c.id === ids[0])?.reasons || [] : [];
    reasons = await ask("Что не понравилось?", "Сохранить «Нет»", body => {
      const boxes = Object.entries(reasonNames).map(([key, text]) =>
        choice(body, "checkbox", "reason", key, text, before.includes(key)));
      return () => boxes.filter(box => box.checked).map(box => box.value);
    });
    if (reasons === null) return false;
  }
  return act("/api/rate", { ids, liked, reasons });
}

async function remove(ids) {
  const one = ids.length === 1 && clips.find(c => c.id === ids[0]);
  const what = one ? `«${one.title}»` : `клипы (${ids.length})`;
  if (!await ask(`Переместить ${what} в корзину компьютера?`, "Удалить")) return false;
  return act("/api/delete", { ids });
}

/* --- просмотр --- */

function current() {
  return clips.find(clip => clip.id === opened);
}

function showPlayerButtons() {
  const clip = current();
  if (!clip) return;
  $("player-title").textContent = clip.title;
  const list = visible();
  const place = list.findIndex(other => other.id === clip.id);
  $("player-info").textContent = `${clip.streamer} · ${clip.date} · ${clip.category} · ${clip.score}`
    + (place < 0 ? "" : ` · ${place + 1} из ${list.length}`);
  mark($("yes"), clip, true, "Да");
  mark($("no"), clip, false, "Нет");
  const address = `/video/${clip.id}?v=${clip.version}`;
  if ($("video").getAttribute("src") !== address) $("video").src = address;
}

function openPlayer(id) {
  opened = id;
  $("player").hidden = false;
  showPlayerButtons();
}

function closePlayer() {
  opened = null;
  $("player").hidden = true;
  $("video").pause();
  $("video").removeAttribute("src");
  $("video").load();  // освобождает файл на компьютере: иначе его не переименовать и не удалить
}

/* Соседний клип в том же порядке и с тем же поиском, что и в списке. */
function turnPage(step) {
  const list = visible();
  const place = list.findIndex(clip => clip.id === opened);
  const next = place < 0 ? null : list[place + step];
  if (!next) return;
  const playing = !video.paused;
  video.pause();
  opened = next.id;
  showPlayerButtons();
  const side = step > 0 ? "from-right" : "from-left";
  $("stage").classList.remove("from-right", "from-left");
  void $("stage").offsetWidth;  // чтобы анимация началась заново
  $("stage").classList.add(side);
  if (playing) video.play().catch(() => {});
}

let swipe = null, swiped = 0;
$("player").addEventListener("pointerdown", event => {
  swipe = event.target === $("seek") ? null : { x: event.clientX, y: event.clientY };
});
$("player").addEventListener("pointerup", event => {
  if (!swipe) return;
  const dx = event.clientX - swipe.x, dy = event.clientY - swipe.y;
  swipe = null;
  if (Math.abs(dx) < 60 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
  swiped = Date.now();
  turnPage(dx < 0 ? 1 : -1);
});
$("player").addEventListener("pointercancel", () => { swipe = null; });
// палец после свайпа не должен ещё и нажать то, над чем его отпустили
$("player").addEventListener("click", event => {
  if (Date.now() - swiped < 300) { event.stopPropagation(); event.preventDefault(); }
}, true);

/* --- плеер --- */

const video = $("video");
const clock = seconds => {
  const whole = Math.floor(seconds || 0);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
};

function showTime() {
  const part = video.duration ? video.currentTime / video.duration : 0;
  $("seek").value = Math.round(part * 1000);
  $("seek").style.setProperty("--done", `${part * 100}%`);
  $("time").textContent = `${clock(video.currentTime)} / ${clock(video.duration)}`;
}

$("stage").onclick = () => (video.paused ? video.play() : video.pause());
video.onplay = () => $("stage").classList.add("playing");
video.onpause = video.onemptied = () => $("stage").classList.remove("playing");
video.ontimeupdate = video.onloadedmetadata = video.ondurationchange = showTime;
$("seek").oninput = () => {
  if (video.duration) video.currentTime = ($("seek").value / 1000) * video.duration;
  showTime();
};

$("close").onclick = closePlayer;
// редактор лежит в отдельном файле: если он не выполнился, об этом надо сказать, а не молчать
$("edit").onclick = () => (typeof openEditor === "function"
  ? openEditor(opened) : report("файл редактора не выполнился"));
$("yes").onclick = () => rate([opened], true);
$("no").onclick = () => rate([opened], false);
$("delete").onclick = () => {
  const id = opened;
  $("video").pause();
  remove([id]);
};
$("rename").onclick = async () => {
  const id = opened;
  const title = await ask("Переименовать клип", "Сохранить", body => {
    const input = element("input");
    input.type = "text";
    input.maxLength = 120;
    input.value = current().title;
    body.append(input);
    return () => input.value;
  });
  if (title === null) return;
  closePlayer();
  if (await act("/api/rename", { id, title })) openPlayer(id);
};

/* --- TikTok --- */

$("send").onclick = async () => {
  const id = opened;
  let state;
  try {
    state = await api("/api/tiktok");
  } catch (error) {
    return status(error.message);
  }
  if (!state.accounts.length) return status("Подключите аккаунт TikTok на компьютере: Настройки → TikTok.");
  if (state.busy) return status("Уже идёт отправка, дождитесь её конца.");
  const account = await ask("Отправить в черновики TikTok?", "Отправить", body => {
    body.append(element("p", "muted", "Видео уйдёт на серверы TikTok. Опубликуете вы сами в приложении."));
    const options = state.accounts.map(a =>
      choice(body, "radio", "account", a.id, a.name, a.id === state.last));
    return () => (options.find(o => o.checked) || options[0]).value;
  });
  if (account === null) return;
  try {
    await api("/api/tiktok", { id, account });
  } catch (error) {
    return status(error.message);
  }
  follow();
};

async function follow() {
  if (following) return;
  following = true;
  try {
    for (;;) {
      const state = await api("/api/tiktok");
      status(state.message, true, state.busy ? state.percent : null);
      if (!state.busy) break;
      await new Promise(resolve => setTimeout(resolve, 1500));
    }
  } catch (error) {
    status(error.message);
  }
  following = false;
}

/* Кнопка «Назад» в приложении: закрывает верхнее окно. false — закрывать нечего. */
window.goBack = () => {
  if (!$("ask").hidden) $("ask-cancel").click();
  else if (!$("editor").hidden) leaveEditor();
  else if (opened !== null) closePlayer();
  else if (selecting) $("select").click();
  else return false;
  return true;
};

/* Пока поверх списка открыто окно, сам список не прокручивается. */
const overlays = () => ["player", "editor", "ask"].map($).filter(Boolean);
const lock = () => document.documentElement.classList.toggle("locked",
  overlays().some(node => !node.hidden));
for (const node of overlays()) {
  new MutationObserver(lock).observe(node, { attributeFilter: ["hidden"] });
}

/* --- тема и запуск --- */

function afterLoad(action) {
  if (document.readyState === "complete") action();
  else addEventListener("load", () => setTimeout(action), { once: true });
}

function setTheme(name) {
  document.documentElement.dataset.theme = name;
  // Приложению — чтобы перекрасить полосы вокруг страницы. Только после загрузки: переход по
  // адресу посреди неё обрывает в приложении остальные файлы, и редактор не подключается.
  if (navigator.userAgent.includes("StreamixApp")) {
    afterLoad(() => { location.href = `streamix://theme/${name}`; });
  }
  try { localStorage.setItem("theme", name); } catch { /* режим инкогнито */ }
}

$("theme").onclick = () =>
  setTheme(document.documentElement.dataset.theme === "mono" ? "classic" : "mono");

let saved;
try { saved = localStorage.getItem("theme"); } catch { saved = null; }
setTheme(saved || "classic");

const refresh = () => {
  if (!document.hidden && $("pair").hidden) {
    sync().catch(error => { if ($("pair").hidden) status(error.message); });
  }
};
setInterval(refresh, SYNC_MS);
document.addEventListener("visibilitychange", refresh);
sync().then(async () => {
  if ((await api("/api/tiktok")).busy) follow();
}).catch(error => { if ($("pair").hidden) status(error.message); });

"use strict";

/* Простой редактор клипа. Кадр рисует компьютер — тем же кодом, что и готовый файл. */

const SLIDER_NAMES = {
  zoom: ["Масштаб", ["blur", "crop", "game_cam", "smart"]],
  x: ["По горизонтали", ["blur", "crop", "game_cam"]],
  y: ["По вертикали", ["blur", "crop", "game_cam", "smart"]],
  cam_share: ["Высота камеры", ["game_cam"]],
  title_size: ["Размер", ["blur", "crop", "game_cam", "smart"]],
  title_y: ["Высота на кадре", ["blur", "crop", "smart"]],
};
const MODE_NAMES = { blur: "На фоне", crop: "Во весь экран", game_cam: "Игра и вебка", smart: "Умный" };

let edit = null;          // { data, values, changed }
let frameBusy = false, frameAgain = false, frameTimer;
let saving = false;

async function openEditor(id) {
  let data;
  status("Открываю редактор…", true);  // видно, что нажатие дошло
  try {
    data = await api(`/api/edit/${id}`);
  } catch (error) {
    return status(error.message);
  }
  status("");
  edit = { data, changed: false, tab: "length",
    values: { ...data.values, start_shift: 0, end_shift: 0, moment: 0 } };
  closePlayer();
  $("edit-title").textContent = data.title;
  $("edit-note").textContent = data.cuts || data.layers
    ? "Разрезы и дорожки, сделанные на компьютере, сохранятся." : "";
  $("edit-frame").removeAttribute("src");
  $("editor").hidden = false;
  buildControls();
  askFrame(0);
}

function closeEditor() {
  edit = null;
  clearTimeout(frameTimer);
  $("editor").hidden = true;
}

async function leaveEditor() {
  if (saving) return closeEditor();
  if (edit.changed && !await ask("Выйти без сохранения?", "Выйти")) return;
  closeEditor();
}

function clipLength() {
  const { data, values } = edit;
  return Math.max(data.length - values.start_shift + values.end_shift, 1);
}

function change(name, value) {
  edit.values[name] = value;
  if (name !== "moment") edit.changed = true;
  askFrame();
}

/* Пока компьютер рисует кадр, запоминается только последний запрос. */
function askFrame(wait = 150) {
  clearTimeout(frameTimer);
  frameTimer = setTimeout(drawFrame, wait);
}

async function drawFrame() {
  if (!edit) return;
  if (frameBusy) { frameAgain = true; return; }
  frameBusy = true;
  const asked = edit;
  try {
    const response = await fetch("/api/edit/frame", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Streamix": "1" },
      body: JSON.stringify({ id: asked.data.id, values: asked.values }),
    });
    if (response.status === 401) return showPair();
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error);
    const picture = URL.createObjectURL(await response.blob());
    if (edit !== asked) return URL.revokeObjectURL(picture);
    const image = $("edit-frame");
    const old = image.src;
    image.onload = () => { if (old) URL.revokeObjectURL(old); };
    image.src = picture;
  } catch (error) {
    if (edit === asked) status(error.message || "Кадр не получился.");
  } finally {
    frameBusy = false;
    if (frameAgain) { frameAgain = false; drawFrame(); }
  }
}

/* --- ползунки и кнопки --- */

/* Ползунок в прокручиваемом списке: касание и прокрутка его не трогают. Значение меняется только
   когда палец ведут вбок — и от прежнего, без прыжка под палец. Точная подгонка — кнопками. */
function guarded(input) {
  const track = element("div", "track");
  let from = null;  // где и с какого значения начали вести
  const set = value => {
    const before = input.value;
    input.value = value;
    if (input.value !== before) input.dispatchEvent(new Event("input"));
  };
  track.onpointerdown = event => {
    from = { x: event.clientX, y: event.clientY, value: Number(input.value), dragging: false };
  };
  track.onpointermove = event => {
    if (!from) return;
    const dx = event.clientX - from.x, dy = event.clientY - from.y;
    if (!from.dragging) {
      if (Math.abs(dx) < 10 || Math.abs(dx) < Math.abs(dy)) return;
      from.dragging = true;
      from.x = event.clientX;  // порог не входит в сдвиг
      track.setPointerCapture?.(event.pointerId);
      return;
    }
    const span = Number(input.max) - Number(input.min);
    set(from.value + (dx / Math.max(input.clientWidth, 1)) * span);
  };
  track.onpointerup = track.onpointercancel = () => { from = null; };
  track.append(input);
  const nudge = (text, label, direction) => {
    const button = element("button", "nudge", text);
    button.type = "button";
    button.setAttribute("aria-label", label);
    button.onclick = () => set(Number(input.value) + direction * Number(input.step));
    return button;
  };
  const row = element("div", "row");
  row.append(nudge("−", "Меньше", -1), track, nudge("+", "Больше", 1));
  return row;
}

function slider(name, text, [low, high], step, show) {
  const row = element("div", "slider");
  const head = element("div", "row");
  const value = element("span", "muted small");
  head.append(element("span", "grow-name", text), value);
  const input = element("input");
  Object.assign(input, { type: "range", min: low, max: high, step });
  input.value = edit.values[name];
  input.setAttribute("aria-label", text);
  const paint = () => {
    const part = high > low ? (input.value - low) / (high - low) : 0;
    input.style.setProperty("--done", `${part * 100}%`);
    value.textContent = show(Number(input.value));
  };
  input.oninput = () => { paint(); change(name, Number(input.value)); };
  paint();
  row.append(head, guarded(input));
  return row;
}

function segmented(options, chosenKey, pick) {
  const box = element("div", "segmented");
  for (const [key, text] of options) {
    const button = element("button", key === chosenKey ? "on" : "", text);
    button.type = "button";
    button.onclick = () => pick(key);
    box.append(button);
  }
  return box;
}

function toggle(name, text) {
  const button = element("button", "toggle");
  button.type = "button";
  const state = element("span", "switch");
  const paint = () => button.classList.toggle("on-switch", edit.values[name]);
  button.append(element("span", "grow-name", text), state);
  button.onclick = () => { change(name, !edit.values[name]); paint(); };
  paint();
  return button;
}

const TABS = [["length", "Длина"], ["view", "Вид"], ["cam", "Вебка"], ["text", "Текст"], ["banner", "Баннер"]];

/* Настройки разложены по вкладкам: нужное видно под кадром почти без прокрутки. */
function buildControls() {
  const { data, values } = edit;
  const mode = values.mode;
  const box = $("edit-controls");
  const scrolled = box.scrollTop;
  box.replaceChildren();
  $("edit-tabs").replaceChildren(...segmented(TABS, edit.tab, key => {
    edit.tab = key;
    buildControls();
    box.scrollTop = 0;
  }).children);
  const percent = v => `${Math.round(v * 100)} %`;
  const position = name => {
    const [text, modes] = SLIDER_NAMES[name];
    if (modes.includes(mode)) box.append(slider(name, text, data.ranges[name], 0.01, percent));
  };

  if (edit.tab === "length") {
    const shift = v => (v > 0 ? `+${v.toFixed(1)} с` : `${v.toFixed(1)} с`);
    const length = element("p", "small");
    const showLength = () => { length.textContent = `Получится ${clipLength().toFixed(1)} с`; };
    const atEdge = (name, text, range) => {
      const row = slider(name, text, range, 0.1, shift);  // с крупным шагом «0» не попадает в сетку
      row.querySelector("input").addEventListener("input", () => {
        // кадр показывает ту границу, которую сейчас двигают
        edit.values.moment = name === "start_shift" ? 0 : Math.max(clipLength() - 0.2, 0);
        moment.value = edit.values.moment;
        showLength();
        paintMoment();
      });
      return row;
    };
    box.append(atEdge("start_shift", "Начало: раньше − / позже +", data.start),
      atEdge("end_shift", "Конец: раньше − / позже +", data.end), length);
    showLength();
  } else if (edit.tab === "view") {
    box.append(segmented(Object.keys(data.modes).map(key => [key, MODE_NAMES[key] || data.modes[key]]),
      mode, key => { change("mode", key); buildControls(); }));
    for (const name of ["zoom", "x", "y"]) position(name);
  } else if (edit.tab === "cam") {
    buildCamera(box, position);
  } else if (edit.tab === "text") {
    const title = element("input");
    Object.assign(title, { type: "text", maxLength: 100, value: values.title, placeholder: "Пусто — без заголовка" });
    title.oninput = () => change("title", title.value);
    box.append(title);
    position("title_size");
    position("title_y");
    box.append(slider("title_seconds", "Сколько показывать",
      [0, Math.min(Math.ceil(data.length), data.ranges.title_seconds[1])], 0.5,
      v => (v ? `${v.toFixed(1)} с` : "весь клип")));
  } else if (data.has_banner) {
    box.append(toggle("banner", "С баннером"));
  } else {
    box.append(element("p", "muted small", "Баннер выбирается на компьютере: Пресеты → Баннер."));
  }
  box.scrollTop = scrolled;
}

function buildCamera(box, position) {
  const values = edit.values;
  if (values.mode !== "game_cam") {
    const turn = element("button", "primary", "Включить «Игра и вебка»");
    turn.type = "button";
    turn.onclick = () => { change("mode", "game_cam"); buildControls(); };
    box.append(element("p", "muted small", "Вебка и картинка вместо неё есть только в виде «Игра и вебка»."), turn);
    return;
  }
  box.append(toggle("cam_on_top", "Камера сверху"));
  position("cam_share");
  const row = element("div", "row grow");
  const choose = element("button", "", values.picture ? "Другая картинка" : "Картинка вместо вебки");
  choose.type = "button";
  choose.onclick = () => $("edit-file").click();
  row.append(choose);
  if (values.picture) {
    const remove = element("button", "danger", "Убрать картинку");
    remove.type = "button";
    remove.onclick = () => {
      delete edit.values.picture_file;
      change("picture", false);
      buildControls();
    };
    row.append(remove);
  }
  box.append(row);
}

const moment = $("edit-moment");

function paintMoment() {
  const length = clipLength();
  moment.max = length.toFixed(1);
  moment.style.setProperty("--done", `${Math.min(moment.value / length, 1) * 100}%`);
  $("edit-clock").textContent = `${clock(moment.value)} / ${clock(length)}`;
}

moment.oninput = () => { paintMoment(); change("moment", Number(moment.value)); };
new MutationObserver(() => {  // при открытии ползунок кадра встаёт в начало
  if (!$("editor").hidden) { moment.value = 0; paintMoment(); }
}).observe($("editor"), { attributeFilter: ["hidden"] });

$("edit-file").onchange = async () => {
  const file = $("edit-file").files[0];
  $("edit-file").value = "";
  if (!file || !edit) return;
  const asked = edit;
  status("Отправляю картинку…", true);
  try {
    const response = await fetch("/api/edit/picture", {
      method: "POST", headers: { "X-Streamix": "1" }, body: file,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || "Картинка не отправилась.");
    if (edit !== asked) return status("");
    status("");
    edit.values.picture_file = data.picture_file;
    change("picture", true);
    buildControls();
  } catch (error) {
    status(error.message);
  }
};

/* --- сохранение --- */

function busy(value) {
  saving = value;
  $("edit-save").disabled = $("edit-copy").disabled = value;
}

async function save(copy) {
  if (!edit || saving) return;
  if (!copy && !await ask("Заменить этот клип?", "Сохранить")) return;
  busy(true);
  try {
    await api("/api/edit/save", { id: edit.data.id, values: edit.values, copy });
    if (edit) edit.changed = false;
    await followSave(true);
  } catch (error) {
    status(error.message);
    busy(false);
  }
}

async function followSave(open) {
  busy(true);
  try {
    for (;;) {
      const state = await api("/api/edit/status");
      status(state.message, state.busy, state.busy ? state.percent : null);
      if (!state.busy) {
        await sync();
        if (open && edit && state.message.startsWith("Готово")) {
          closeEditor();
          openPlayer(state.done);
        }
        break;
      }
      await new Promise(resolve => setTimeout(resolve, 700));
    }
  } catch (error) {
    status(error.message);
  }
  busy(false);
}

$("edit-close").onclick = leaveEditor;
$("edit-save").onclick = () => save(false);
$("edit-copy").onclick = () => save(true);

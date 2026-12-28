"use strict";
const $ = id => document.getElementById(id);
const video = $("video"), filter = $("filter"), sort = $("sort");
const folderInput = $("folder-path"), openFolderBtn = $("open-folder");
const byName = new Intl.Collator(undefined, {numeric: true, sensitivity: "base"});
let state = {clips: [], rejected: 0, canUndo: false, folder: "", folderPath: "", hasFolder: false};
let visible = [], current = null, inBin = false, busy = false;

function message(text = "", error = false) {
  $("status").textContent = text;
  $("status").classList.toggle("error", error);
}

async function request(path, data) {
  const res = await fetch("api/" + path, data === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Viewer": "1"},
    body: JSON.stringify(data)
  });
  const result = await res.json();
  if (!res.ok) throw new Error(result.error || "Request failed.");
  return result;
}

function stop() {
  video.pause();
  video.removeAttribute("src");
  video.load();
  video.hidden = true;
}

function preview(name) {
  if (name === current && video.hasAttribute("src")) return;
  stop();
  current = name;
  if (!name) return;
  video.src = "media/" + encodeURIComponent(name) + (inBin ? "?bin=1" : "");
  video.hidden = false;
  video.muted = $("mute").checked;
  video.loop = $("loop").checked;
  video.playbackRate = Number($("speed").value);
  video.play().catch(e => {
    if (e.name === "NotAllowedError") message("Click Play to start preview.");
  });
}

function syncFolderInput() {
  const value = state.folderPath || "";
  if (document.activeElement !== folderInput) {
    folderInput.value = value;
  }
  folderInput.title = value || "No folder chosen";
  updateOpenButton();
}

function updateOpenButton() {
  const typed = folderInput.value.trim();
  const changed = typed.length > 0 && typed !== (state.folderPath || "");
  openFolderBtn.hidden = !changed;
  openFolderBtn.disabled = busy || !changed;
}

function controls() {
  const idx = visible.findIndex(c => c.name === current);
  const clip = visible[idx];
  const hasFolder = !!state.hasFolder;
  syncFolderInput();
  document.title = state.folder ? state.folder + " — Clip Viewer" : "Clip Viewer";
  $("rejected").textContent = "Rejected (" + state.rejected + ")";
  $("queue").setAttribute("aria-pressed", String(!inBin));
  $("rejected").setAttribute("aria-pressed", String(inBin));
  $("count").textContent = hasFolder ? visible.length + " of " + state.clips.length + " clips" : "No folder chosen";
  $("position").textContent = clip ? (idx + 1) + " / " + visible.length : "PREVIEW";
  $("title").textContent = clip ? clip.name : (hasFolder ? "No clips to show" : "Choose a folder");
  $("meta").textContent = clip ? (clip.size / 1048576).toFixed(2) + " MB" : "";
  $("empty").hidden = !!clip;
  $("empty").textContent = !hasFolder
    ? "Choose a folder with Browse… to start viewing clips."
    : (filter.value ? "No clips match your search." : (inBin ? "No rejected clips." : "No supported clips in this folder."));
  $("bin").textContent = inBin ? "Restore & next" : "Bin & next";
  $("bin").disabled = busy || !clip;
  $("prev").disabled = busy || idx <= 0;
  $("next").disabled = busy || idx < 0 || idx >= visible.length - 1;
  $("undo").disabled = busy || !state.canUndo;
  $("browse").disabled = busy;
  folderInput.disabled = busy;
  for (const id of ["refresh", "queue", "rejected"]) $(id).disabled = busy || !hasFolder;
  $("full").disabled = busy || !clip;
  const list = $("clips");
  for (const node of list.querySelectorAll("button")) {
    if (node.dataset.name === current) {
      node.setAttribute("aria-current", "true");
      node.scrollIntoView({block: "nearest"});
    } else {
      node.removeAttribute("aria-current");
    }
  }
}

function select(name) {
  preview(name);
  controls();
}

function render(wanted = current, fallbackIndex = 0) {
  const words = filter.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  visible = state.clips.filter(c => words.every(w => c.name.toLowerCase().includes(w)));
  visible.sort((a, b) => {
    const tie = byName.compare(a.name, b.name);
    if (sort.value === "recent") return b.time - a.time || tie;
    if (sort.value === "size") return b.size - a.size || tie;
    return sort.value === "za" ? -tie : tie;
  });
  const rows = document.createDocumentFragment();
  for (const clip of visible) {
    const li = document.createElement("li"), btn = document.createElement("button");
    btn.className = "clip";
    btn.dataset.name = clip.name;
    btn.textContent = clip.name;
    btn.title = clip.name;
    btn.onclick = () => {
      if (!busy) {
        message();
        select(clip.name);
      }
    };
    li.append(btn);
    rows.append(li);
  }
  $("clips").replaceChildren(rows);
  const target = visible.some(c => c.name === wanted)
    ? wanted
    : visible[Math.min(fallbackIndex, visible.length - 1)]?.name;
  select(target || null);
}

async function sync(wanted = current, index = 0) {
  state = await request("state" + (inBin ? "?bin=1" : ""));
  render(wanted, index);
}

async function switchToLoadedFolder(folderPath) {
  stop();
  current = null;
  inBin = false;
  filter.value = "";
  folderInput.value = folderPath || "";
  await sync(null);
  message("Opened folder: " + folderPath);
}

async function browse() {
  if (busy) return;
  busy = true;
  controls();
  message("Choose a folder…");
  try {
    const result = await request("browse", {});
    if (result.cancelled) {
      message();
      return;
    }
    await switchToLoadedFolder(result.folderPath);
  } catch (e) {
    message(e.message, true);
  } finally {
    busy = false;
    controls();
  }
}

async function openEnteredFolder(ev) {
  if (ev) ev.preventDefault();
  if (busy) return;
  const typed = folderInput.value.trim();
  if (!typed || typed === (state.folderPath || "")) return;
  busy = true;
  controls();
  try {
    const result = await request("folder", {path: typed});
    folderInput.blur();
    await switchToLoadedFolder(result.folderPath);
  } catch (e) {
    message(e.message, true);
    folderInput.focus();
  } finally {
    busy = false;
    controls();
  }
}

async function goBin(value) {
  if (busy || value === inBin || !state.hasFolder) return;
  const old = inBin;
  busy = true;
  controls();
  try {
    stop();
    current = null;
    inBin = value;
    message();
    await sync(null);
  } catch (e) {
    inBin = old;
    render();
    message(e.message, true);
  } finally {
    busy = false;
    controls();
  }
}

function navigate(step) {
  if (busy) return;
  const i = visible.findIndex(c => c.name === current) + step;
  if (visible[i]) {
    message();
    select(visible[i].name);
  }
}

async function move() {
  if (busy || !current) return;
  const name = current, i = visible.findIndex(c => c.name === name);
  const after = visible[i + 1]?.name || visible[i - 1]?.name || null;
  busy = true;
  controls();
  stop();
  try {
    await request(inBin ? "restore" : "reject", {name});
    current = null;
    await sync(after, i);
    message(inBin ? "Restored: " + name : "Moved to Rejected: " + name);
  } catch (e) {
    if (!video.hasAttribute("src")) preview(name);
    message(e.message, true);
  } finally {
    busy = false;
    controls();
  }
}

async function undo() {
  if (busy || !state.canUndo) return;
  busy = true;
  controls();
  try {
    const result = await request("undo", {});
    await sync(result.rejected === inBin ? result.name : current);
    message("Undid move: " + result.name);
  } catch (e) {
    message(e.message, true);
  } finally {
    busy = false;
    controls();
  }
}

async function refresh() {
  if (busy || !state.hasFolder) return;
  busy = true;
  controls();
  try {
    await sync();
    message("Folder refreshed.");
  } catch (e) {
    message(e.message, true);
  } finally {
    busy = false;
    controls();
  }
}

$("queue").onclick = () => goBin(false);
$("rejected").onclick = () => goBin(true);
$("prev").onclick = () => navigate(-1);
$("next").onclick = () => navigate(1);
$("bin").onclick = move;
$("undo").onclick = undo;
$("refresh").onclick = refresh;
$("browse").onclick = browse;
$("folder-form").addEventListener("submit", openEnteredFolder);
folderInput.addEventListener("input", updateOpenButton);
folderInput.addEventListener("keydown", ev => {
  if (ev.key === "Escape") {
    folderInput.value = state.folderPath || "";
    updateOpenButton();
    folderInput.blur();
  }
});
filter.addEventListener("input", () => render());
sort.onchange = () => render();
$("loop").onchange = () => { video.loop = $("loop").checked; };
$("mute").onchange = () => { video.muted = $("mute").checked; };
$("speed").onchange = () => { video.playbackRate = Number($("speed").value); };
$("full").onclick = () => {
  if (current) video.requestFullscreen().catch(() => message("Fullscreen is unavailable.", true));
};
video.addEventListener("volumechange", () => { $("mute").checked = video.muted; });
video.addEventListener("error", () => {
  if (video.hasAttribute("src")) message("This video could not be played. Try the next clip.", true);
});
window.addEventListener("keydown", ev => {
  if (ev.altKey || ev.metaKey) return;
  if (ev.ctrlKey && ev.key.toLowerCase() === "o") {
    ev.preventDefault();
    if (!ev.repeat) browse();
    return;
  }
  if (ev.target.matches("input,select,textarea")) return;
  if (ev.ctrlKey && ev.key.toLowerCase() === "z") {
    ev.preventDefault();
    if (!ev.repeat) undo();
    return;
  }
  if (ev.ctrlKey) return;
  const action = {
    "ArrowUp": () => navigate(-1),
    "ArrowDown": () => navigate(1),
    "Delete": () => { if (!ev.repeat) move(); },
    "/": () => filter.focus(),
    " ": () => {
      if (current) {
        if (video.paused) video.play().catch(() => {});
        else video.pause();
      }
    }
  }[ev.key];
  if (action && !(ev.key === " " && ev.target.matches("button,video"))) {
    ev.preventDefault();
    action();
  }
});
setInterval(() => fetch("api/ping").catch(() => {}), 25000);
sync().catch(e => message(e.message, true));

"use strict";
const TOKEN = new URLSearchParams(location.search).get("t") || "";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let state = null;
let groups = [];
let shown = 0;
const removeSet = new Set();
const PAGE = 40;

// ---------------------------------------------------------------- api
async function api(path, body) {
  const opt = { headers: { "X-Token": TOKEN } };
  if (body !== undefined) {
    opt.method = "POST";
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `Request failed (${r.status})`);
  return data;
}
function toast(msg, isErr) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast" + (isErr ? " err" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), isErr ? 7000 : 3500);
}
async function safely(fn) {
  try { return await fn(); } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- formatting
function bytes(n) {
  if (!n) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), 4);
  return (n / 1024 ** i).toFixed(i >= 3 ? 2 : i ? 1 : 0) + " " + u[i];
}
const num = (n) => (n || 0).toLocaleString();
const day = (s) => (s ? new Date(s.replace(" ", "T")).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "—");
const when = (s) => (s ? new Date(s.replace(" ", "T")).toLocaleString(undefined, { year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "—");

// ---------------------------------------------------------------- tabs
document.querySelectorAll("nav button").forEach((b) =>
  b.addEventListener("click", () => showTab(b.dataset.tab))
);
function showTab(name) {
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + name));
  if (name === "quarantine") loadBatches();
  if (name === "home") refresh();
  if (name === "settings") loadSettings();
  if (name === "history") loadHistory();
  if (name === "mirror") refresh();
  window.scrollTo(0, 0);
}

// ---------------------------------------------------------------- home
async function refresh() {
  state = await api("/api/state");
  const s = state.stats;
  $("noVault").classList.toggle("hidden", !!state.vault);
  $("haveVault").classList.toggle("hidden", !state.vault);
  $("driveBadge").textContent = state.vault ? "Drive: " + state.vault : "No drive selected";
  $("quitBtn").classList.toggle("hidden", state.mode !== "browser");
  const cfg = state.settings || {};
  applyTheme(cfg.theme);
  $("libError").classList.toggle("hidden", !state.lib_error);
  $("libError").textContent = state.lib_error ? "Couldn't open the backup drive: " + state.lib_error : "";
  $("updatedNote").classList.toggle("hidden", !state.updated_from);
  if (state.updated_from) {
    $("updatedNote").innerHTML = `Rainbarrel was updated to version ${esc(state.version)}. Your settings, history and photos are unchanged.
      <button class="secondary small-btn" id="dismissUpdated">OK</button>`;
    $("dismissUpdated").onclick = () => safely(async () => { await api("/api/updated/dismiss", {}); $("updatedNote").classList.add("hidden"); });
  }
  if (!refresh.defaultsSet) {
    refresh.defaultsSet = true;
    $("delSrc").checked = !!cfg.delete_source_default;
    if (cfg.dupe_distance) $("distance").value = String(cfg.dupe_distance);
  }
  if (!$("mirrorPath").value && cfg.mirror_target) $("mirrorPath").value = cfg.mirror_target;
  $("labelList").innerHTML = (state.labels || []).map((l) => `<option value="${esc(l)}">`).join("");
  if (!$("srcPath").value && state.last_source) $("srcPath").value = state.last_source;
  if (!$("label").value && state.labels?.length) $("label").value = state.labels[0];
  if (state.job && !state.job.finished) watchJob();
  if (!s) return;

  const used = s.disk_total - s.disk_free;
  $("statTiles").innerHTML = `
    <div class="stat"><div class="v">${num(s.photos)}</div><div class="k">Photos</div></div>
    <div class="stat"><div class="v">${num(s.videos)}</div><div class="k">Videos</div></div>
    <div class="stat"><div class="v">${bytes(s.bytes)}</div><div class="k">Backed up</div></div>
    <div class="stat"><div class="v">${bytes(s.disk_free)}</div><div class="k">Free on drive</div>
      <div class="meter"><div style="width:${s.disk_total ? (100 * used) / s.disk_total : 0}%"></div></div></div>`;

  const last = s.imports.find((i) => i.finished_at);
  if (last && cfg.backup_every_months === 0) {
    $("nextDue").innerHTML = `Whenever you like <span class="muted small">(last backup ${day(last.finished_at)}; reminders are off in Settings)</span>`;
  } else if (!last) {
    $("nextDue").textContent = "No backups yet — let's do the first one.";
  } else {
    const due = new Date(last.finished_at.replace(" ", "T"));
    due.setMonth(due.getMonth() + (cfg.backup_every_months || 3));
    const daysLeft = Math.round((due - new Date()) / 864e5);
    $("nextDue").innerHTML = daysLeft <= 0
      ? `<span style="color:var(--warn)">Due now</span> (last backup ${day(last.finished_at)})`
      : `${due.toLocaleDateString(undefined, { month: "long", day: "numeric", year: "numeric" })} <span class="muted small">(in ${daysLeft} days)</span>`;
  }
  const withDates = s.by_source.filter((r) => r.newest_taken);
  $("pullFrom").classList.toggle("hidden", !withDates.length);
  $("pullFrom").innerHTML = `<div class="muted small">Next time, download photos taken on or after:</div>` +
    withDates.map((r) => `<div><b>${day(r.newest_taken)}</b>${s.by_source.length > 1 ? ` <span class="muted">— ${esc(r.source)}</span>` : ""}</div>`).join("") +
    `<div class="muted small">Starting on that same day is fine: anything already backed up is skipped.</div>`;
  $("bySource").innerHTML = s.by_source.length
    ? `<tr><th>Source</th><th class="num">Files</th><th>Newest photo</th><th>Last backed up</th></tr>` +
      s.by_source.map((r) => `<tr><td>${esc(r.source)}</td><td class="num">${num(r.n)}</td><td>${day(r.newest_taken)}</td><td>${day(r.last)}</td></tr>`).join("")
    : `<tr><td class="muted">Nothing yet.</td></tr>`;
  $("importsTable").innerHTML = s.imports.length
    ? `<tr><th>When</th><th>Whose</th><th class="num">Added</th><th class="num">Already had</th><th class="num">Size</th><th class="num">Problems</th></tr>` +
      s.imports.map((i) => `<tr><td>${when(i.started_at)}</td><td>${esc(i.label || "—")}</td><td class="num">${num(i.added)}</td>
        <td class="num">${num(i.skipped)}</td><td class="num">${bytes(i.bytes_added)}</td>
        <td class="num">${i.errors ? `<span class="result-bad">${i.errors}</span>` : "0"}</td></tr>`).join("")
    : `<tr><td class="muted">No backups yet.</td></tr>`;
  $("vaultLoc").textContent = state.vault;
  $("lastVerify").textContent = s.last_verify ? `Last check: ${when(s.last_verify.at)} — ${s.last_verify.info}` : "Never run.";
  $("lastMirror").textContent = s.last_mirror ? `Last updated ${when(s.last_mirror.at)} — ${s.last_mirror.info}` : "Never made.";

  // reminders that need doing
  const notes = [];
  const monthsAgo = (iso, m) => { if (!iso) return true; const d = new Date(iso.replace(" ", "T")); d.setMonth(d.getMonth() + m); return d <= new Date(); };
  const firstBackup = [...s.imports].reverse().find((i) => i.finished_at)?.finished_at;
  if (cfg.health_every_months && s.photos + s.videos > 0 && monthsAgo(s.last_verify?.at || firstBackup, cfg.health_every_months))
    notes.push(`<b>Health check due.</b> ${s.last_verify ? "Last run " + day(s.last_verify.at) + "." : "It hasn't been run yet."}
      <button class="secondary small-btn" data-go="health">Go</button>`);
  if (cfg.mirror_target && last && (!s.last_mirror || s.last_mirror.at < last.finished_at))
    notes.push(`<b>Second copy is out of date.</b> New photos were backed up since it was last updated.
      <button class="secondary small-btn" data-go="mirror">Go</button>`);
  if (s.disk_total && s.disk_free / s.disk_total < 0.1)
    notes.push(`<b>The backup drive is almost full</b> (${bytes(s.disk_free)} left).`);
  if (s.quarantined)
    notes.push(`${num(s.quarantined)} removed duplicates (${bytes(s.q_bytes)}) are waiting in Removed items.
      <button class="secondary small-btn" data-go="quarantine">Review</button>`);
  $("reminders").innerHTML = notes.map((n) => `<div class="note">${n}</div>`).join("") + (notes.length ? '<div style="height:16px"></div>' : "");
  $("reminders").querySelectorAll("[data-go]").forEach((b) => (b.onclick = () => showTab(b.dataset.go)));
}

$("browseVault").onclick = () => safely(async () => {
  const r = await api("/api/browse", { title: "Choose your backup drive" });
  if (r.path) $("vaultPath").value = r.path;
});
$("setVault").onclick = () => safely(async () => {
  const r = await api("/api/vault", { path: $("vaultPath").value });
  toast("Backup drive set: " + r.vault);
  refresh();
});
$("changeVault").onclick = () => { $("noVault").classList.remove("hidden"); $("haveVault").classList.add("hidden"); };
$("setChangeVault").onclick = () => { showTab("home"); $("changeVault").onclick(); };
$("setOpenVault").onclick = () => safely(() => api("/api/open-vault", {}));
$("openVault").onclick = () => safely(() => api("/api/open-vault", {}));
$("goImport").onclick = () => showTab("import");

// ---------------------------------------------------------------- import
$("browseSrc").onclick = () => safely(async () => {
  const r = await api("/api/browse", { title: "Choose the folder with your new photos" });
  if (r.path) { $("srcPath").value = r.path; previewSrc(); }
});
$("previewSrc").onclick = () => previewSrc();
async function previewSrc() {
  await safely(async () => {
    const r = await api("/api/import/preview", { source: $("srcPath").value });
    const out = $("previewOut");
    out.classList.remove("hidden", "warn");
    const parts = [`<b>${num(r.photos)}</b> photos`, `<b>${num(r.videos)}</b> videos`];
    if (r.zips) parts.push(`<b>${num(r.zips)}</b> zip files (will be unpacked)`);
    let html = `Found ${parts.join(", ")} — ${bytes(r.bytes)} in total.`;
    if (r.bytes > r.disk_free) {
      out.classList.add("warn");
      html += ` <b>The drive only has ${bytes(r.disk_free)} free.</b> Some of these may already be backed up (they'll be skipped), but it may run out of space.`;
    } else if (!r.photos && !r.videos && !r.zips) {
      out.classList.add("warn");
      html = "No photos or videos found in that folder.";
    }
    out.innerHTML = html;
  });
}
$("startImport").onclick = () => safely(async () => {
  if (!$("srcPath").value.trim()) throw new Error("Choose the folder with your new photos first.");
  if (!$("label").value.trim() && !confirm("You didn't say whose photos these are. Continue anyway?")) return;
  if ($("delSrc").checked && /icloud/i.test($("srcPath").value))
    throw new Error("“Delete after copying” can't be used on an iCloud folder: deleting there can delete the photos from iCloud. Untick it and try again.");
  if ($("delSrc").checked && !confirm("Files in the chosen folder will be deleted after they're safely copied to the drive. Continue?")) return;
  await api("/api/import/start", { source: $("srcPath").value, label: $("label").value, delete_source: $("delSrc").checked });
  watchJob();
});

// ---------------------------------------------------------------- job progress
let watching = false;
async function watchJob() {
  if (watching) return;
  watching = true;
  $("jobPanel").classList.remove("hidden");
  $("jobClose").classList.add("hidden");
  $("jobCancel").classList.remove("hidden");
  $("jobResult").innerHTML = "";
  try {
    for (;;) {
      const { job } = await api("/api/job");
      if (!job) break;
      $("jobTitle").textContent = job.title;
      $("jobPhase").textContent = job.phase;
      const pct = job.total ? Math.round((100 * job.done) / job.total) : (job.finished ? 100 : 0);
      $("jobBar").style.width = pct + "%";
      $("jobCount").textContent = job.total ? `${num(job.done)} of ${num(job.total)}${job.message ? " · " + job.message : ""}` : job.message;
      const log = $("jobLog");
      log.textContent = job.log.join("\n");
      log.scrollTop = log.scrollHeight;
      if (job.finished) { showResult(job); break; }
      await new Promise((r) => setTimeout(r, 700));
    }
  } catch (e) {
    toast(e.message, true);
  }
  watching = false;
}
function showResult(job) {
  if (!job.error && !job.cancelled) $("jobBar").style.width = "100%";
  $("jobCancel").classList.add("hidden");
  $("jobClose").classList.remove("hidden");
  const r = job.result || {};
  let html = "";
  if (job.error) html = `<p class="result-bad">Stopped: ${esc(job.error)}</p>`;
  else if (job.cancelled || r.cancelled) html = `<p class="result-bad">Cancelled. Anything already copied is safe; run it again to finish.</p>`;
  else if (job.title === "Backing up photos") {
    html = `<p class="result-ok">Backup finished.</p>
      <p><b>${num(r.added)}</b> new files copied (${bytes(r.bytes_added)}) ·
      <b>${num(r.skipped)}</b> were already on the drive${r.errors ? ` · <span class="result-bad">${r.errors} problems (see list above)</span>` : ""}
      ${r.ignored ? ` · ${num(r.ignored)} non-photo files ignored` : ""}</p>`;
  } else if (job.title === "Finding duplicates") {
    html = r.groups ? `<p class="result-ok">Found ${num(r.groups)} groups of look-alike photos.</p>` : `<p class="result-ok">No duplicates found. 🎉</p>`;
    loadGroups();
  } else if (job.title === "Changing folder layout") {
    html = `<p class="result-ok">Done. ${num(r.moved)} files moved into the new folders.</p>`;
  } else if (job.title === "Updating second copy") {
    html = `<p class="${r.errors ? "result-bad" : "result-ok"}">Second copy updated.</p>
      <p><b>${num(r.copied)}</b> files copied (${bytes(r.bytes)}) · ${num(r.same)} already there · ${num(r.removed)} removed
      ${r.errors ? ` · <span class="result-bad">${r.errors} problems (see list above)</span>` : ""}</p>`;
  } else if (job.title === "Health check") {
    renderVerify(r);
    html = r.missing?.length || r.damaged?.length
      ? `<p class="result-bad">Problems found — see the Health check page.</p>`
      : `<p class="result-ok">All ${num(r.checked)} files are intact.</p>`;
  }
  $("jobResult").innerHTML = html;
}
$("jobCancel").onclick = () => safely(() => api("/api/job/cancel", {}));
$("jobClose").onclick = () => safely(async () => {
  const wasBackup = $("jobTitle").textContent === "Backing up photos";
  await api("/api/job/dismiss", {});
  $("jobPanel").classList.add("hidden");
  wasBackup ? showTab("home") : refresh();
});

// ---------------------------------------------------------------- duplicates
$("scanDupes").onclick = () => safely(async () => {
  await api("/api/similar/scan", { distance: +$("distance").value });
  watchJob();
});
async function loadGroups() {
  const r = await api("/api/similar");
  groups = r.groups;
  removeSet.clear();
  shown = 0;
  $("groups").innerHTML = "";
  $("dupesSummary").classList.toggle("hidden", !groups.length);
  renderMore();
  updateCount();
}
function renderMore() {
  const frag = document.createDocumentFragment();
  for (const g of groups.slice(shown, shown + PAGE)) {
    const div = document.createElement("div");
    div.className = "group";
    const total = g.items.reduce((a, b) => a + b.size, 0);
    div.innerHTML = `<div class="ghead">${g.items.length} copies · ${bytes(total)} · taken ${when(g.items[0].taken_at)}
      ${g.exact_look ? "· look identical" : "· similar"}</div><div class="tiles"></div>`;
    const tiles = div.querySelector(".tiles");
    for (const it of g.items) {
      const t = document.createElement("div");
      t.className = "tile";
      t.dataset.id = it.id;
      t.innerHTML = `<span class="flag"></span><span class="zoom" title="View larger">⤢</span>
        <img loading="lazy" src="/api/thumb/${it.id}?t=${TOKEN}" alt="">
        <div class="meta"><b>${esc(it.name)}</b><br>${it.width}×${it.height} · ${bytes(it.size)}<br>
        ${esc(it.source || "")} ${it.live ? '<span class="pill live">LIVE</span>' : ""}<br>
        <span class="muted path" title="${esc(it.rel_path)}">${esc(it.rel_path)}</span></div>`;
      t.querySelector(".zoom").onclick = (e) => { e.stopPropagation(); openViewer(it); };
      t.onclick = () => { removeSet.has(it.id) ? removeSet.delete(it.id) : removeSet.add(it.id); paintTile(t, it); updateCount(); };
      tiles.appendChild(t);
      paintTile(t, it);
    }
    frag.appendChild(div);
  }
  shown = Math.min(shown + PAGE, groups.length);
  $("groups").appendChild(frag);
  $("moreGroups").classList.toggle("hidden", shown >= groups.length);
}
function paintTile(t, it) {
  const rm = removeSet.has(it.id);
  t.classList.toggle("remove", rm);
  t.querySelector(".flag").innerHTML = rm ? '<span class="pill rm">REMOVE</span>' : it.keep ? '<span class="pill keep">KEEP</span>' : "";
}
function updateCount() {
  const files = groups.reduce((a, g) => a + g.items.length, 0);
  let freed = 0;
  for (const g of groups) for (const it of g.items) if (removeSet.has(it.id)) freed += it.size;
  $("dupesCount").innerHTML = `<b>${num(groups.length)}</b> groups · ${num(files)} photos · <b>${num(removeSet.size)}</b> selected (${bytes(freed)})`;
  $("removeSel").disabled = !removeSet.size;
}
$("showMore").onclick = renderMore;
$("selectAllSuggested").onclick = () => {
  for (const g of groups) {
    for (const it of g.items) if (!it.keep) removeSet.add(it.id);
    // never select every copy in a group
    if (g.items.every((it) => removeSet.has(it.id))) removeSet.delete(g.items[0].id);
  }
  document.querySelectorAll(".tile").forEach((t) => {
    const it = findItem(+t.dataset.id);
    if (it) paintTile(t, it);
  });
  updateCount();
};
$("clearSel").onclick = () => {
  removeSet.clear();
  document.querySelectorAll(".tile").forEach((t) => { const it = findItem(+t.dataset.id); if (it) paintTile(t, it); });
  updateCount();
};
function findItem(id) {
  for (const g of groups) for (const it of g.items) if (it.id === id) return it;
}
$("removeSel").onclick = () => safely(async () => {
  const allGone = groups.filter((g) => g.items.every((it) => removeSet.has(it.id))).length;
  if (allGone && !confirm(`${allGone} group(s) would have NO copy left. Remove them anyway?`)) return;
  if (!confirm(`Move ${removeSet.size} photo(s) to Removed items? You can restore them later.`)) return;
  const r = await api("/api/similar/remove", { ids: [...removeSet] });
  toast(`Moved ${r.moved} file(s) to Removed items.`);
  loadGroups();
});
function openViewer(it) {
  $("viewerImg").src = `/api/view/${it.id}?t=${TOKEN}`;
  $("viewerCap").textContent = `${it.rel_path} · ${it.width}×${it.height} · ${bytes(it.size)}`;
  $("viewer").classList.remove("hidden");
}
$("viewer").onclick = () => { $("viewer").classList.add("hidden"); $("viewerImg").src = ""; };
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("viewer").classList.contains("hidden")) $("viewer").onclick(); });

// ---------------------------------------------------------------- quarantine
async function loadBatches() {
  await safely(async () => {
    const r = await api("/api/quarantine");
    const box = $("batches");
    if (!r.batches.length) { box.innerHTML = `<div class="card muted">Nothing here.</div>`; return; }
    box.innerHTML = r.batches.map((b) => `
      <div class="card" data-batch="${esc(b.batch)}">
        <div class="row between">
          <div><b>Removed ${esc(b.batch.replace("_", " at ").replace(/(\d\d)(\d\d)(\d\d)$/, "$1:$2"))}</b>
            <span class="muted">— ${num(b.n)} files, ${bytes(b.bytes)}</span></div>
          <div class="row">
            <button class="secondary" data-act="look">Look</button>
            <button class="secondary" data-act="restore">Restore all</button>
            <button class="danger" data-act="purge">Delete permanently</button>
          </div>
        </div>
        <div class="tiles hidden" style="margin-top:12px"></div>
      </div>`).join("");
    box.querySelectorAll("[data-act]").forEach((btn) => {
      const card = btn.closest("[data-batch]");
      const batch = card.dataset.batch;
      btn.onclick = () => safely(async () => {
        if (btn.dataset.act === "look") {
          const tiles = card.querySelector(".tiles");
          if (tiles.classList.toggle("hidden")) return;
          const { items } = await api("/api/quarantine/items?batch=" + encodeURIComponent(batch));
          tiles.innerHTML = items.map((it) => `<div class="tile" data-id="${it.id}">
              ${it.kind === "image" ? `<img loading="lazy" src="/api/thumb/${it.id}?t=${TOKEN}" alt="">` : `<div class="muted" style="height:150px;display:flex;align-items:center;justify-content:center">🎬 video</div>`}
              <div class="meta"><b>${esc(it.name)}</b><br>${bytes(it.size)}</div>
              <button class="secondary" style="margin-top:6px;width:100%">Restore</button></div>`).join("");
          tiles.querySelectorAll(".tile button").forEach((b) => b.onclick = () => safely(async () => {
            await api("/api/quarantine/restore", { ids: [+b.closest(".tile").dataset.id] });
            toast("Restored.");
            loadBatches();
          }));
        } else if (btn.dataset.act === "restore") {
          const r = await api("/api/quarantine/restore", { batch });
          toast(`Restored ${r.restored} file(s).`);
          loadBatches();
        } else if (btn.dataset.act === "purge") {
          if (!confirm("Permanently delete these files from the backup drive? This cannot be undone.\n\n(Make sure the photos you kept look right first.)")) return;
          const r = await api("/api/quarantine/purge", { batch, confirm: "DELETE" });
          toast(`Deleted ${r.deleted} file(s).`);
          loadBatches();
        }
      });
    });
  });
}

// ---------------------------------------------------------------- health
$("runVerify").onclick = () => safely(async () => { await api("/api/verify", {}); watchJob(); });
function renderVerify(r) {
  if (!r || r.cancelled) return;
  const list = (title, arr, cls) => arr.length
    ? `<div class="card"><h2 class="${cls}">${title} (${arr.length})</h2><pre class="mono" style="max-height:240px;overflow:auto">${esc(arr.join("\n"))}</pre></div>` : "";
  let html = `<div class="card"><p class="${r.missing.length || r.damaged.length ? "result-bad" : "result-ok"}">
    Checked ${num(r.checked)} files: ${r.missing.length} missing, ${r.damaged.length} damaged.</p>`;
  if (r.missing.length || r.damaged.length)
    html += `<p>Missing or damaged files need to be restored from iCloud or your other backup copy, then backed up again.</p>`;
  html += `</div>`;
  html += list("Missing", r.missing, "result-bad") + list("Damaged", r.damaged, "result-bad");
  if (r.untracked_count)
    html += `<div class="card"><h2>Files in the Library folder that Rainbarrel didn't put there (${r.untracked_count})</h2>
      <p class="muted">These aren't tracked or checked. To bring them in properly: move them out of the Library folder to a
      folder on this computer, then back them up from the “Back up photos” page.</p>
      <pre class="mono" style="max-height:200px;overflow:auto">${esc(r.untracked.join("\n"))}</pre></div>`;
  $("verifyOut").innerHTML = html;
}

// ---------------------------------------------------------------- second copy
$("browseMirror").onclick = () => safely(async () => {
  const r = await api("/api/browse", { title: "Choose the second drive" });
  if (r.path) $("mirrorPath").value = r.path;
});
$("runMirror").onclick = () => safely(async () => {
  if (!$("mirrorPath").value.trim()) throw new Error("Choose the second drive first.");
  await api("/api/mirror", { target: $("mirrorPath").value });
  watchJob();
});

// ---------------------------------------------------------------- history
const EVENT_NAMES = { quarantine: "Removed duplicates", purge: "Deleted permanently", verify: "Health check",
  mirror: "Second copy updated", reorganize: "Folder layout changed" };
async function loadHistory() {
  await safely(async () => {
    const h = await api("/api/history");
    $("historyImports").innerHTML = h.imports.length
      ? `<tr><th>When</th><th>Whose</th><th>From</th><th class="num">Added</th><th class="num">Already had</th><th class="num">Size</th><th class="num">Problems</th></tr>` +
        h.imports.map((i) => `<tr><td>${when(i.started_at)}</td><td>${esc(i.label || "—")}</td>
          <td class="mono small" title="${esc(i.source_path)}">${esc(i.source_path)}</td><td class="num">${num(i.added)}</td>
          <td class="num">${num(i.skipped)}</td><td class="num">${bytes(i.bytes_added)}</td>
          <td class="num">${i.errors ? `<span class="result-bad">${i.errors}</span>` : "0"}</td></tr>`).join("")
      : `<tr><td class="muted">No backups yet.</td></tr>`;
    $("historyEvents").innerHTML = h.events.length
      ? `<tr><th>When</th><th>What</th><th>Details</th></tr>` +
        h.events.map((e) => `<tr><td>${when(e.at)}</td><td>${esc(EVENT_NAMES[e.kind] || e.kind)}</td><td class="small">${esc(e.info)}</td></tr>`).join("")
      : `<tr><td class="muted">Nothing yet.</td></tr>`;
  });
}

// ---------------------------------------------------------------- settings
let settingsCache = null;
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme || "system";
}
async function saveSetting(changes) {
  await safely(async () => {
    const r = await api("/api/settings", { changes });
    settingsCache = r.settings;
    if (state) state.settings = r.settings;
    applyTheme(r.settings.theme);
    toast("Saved.");
  });
}
async function loadSettings() {
  await safely(async () => {
    const r = await api("/api/settings");
    const c = (settingsCache = r.settings);
    $("setVaultLoc").textContent = state?.vault || "No drive selected";
    $("setLayout").innerHTML = Object.entries(r.layouts).map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join("");
    if (r.layout) $("setLayout").value = r.layout;
    $("setLayout").disabled = $("applyLayout").disabled = !r.layout;
    $("setLayout").dataset.current = r.layout || "";
    $("setSplit").checked = !!r.split_media;
    $("setSplit").disabled = !r.layout;
    $("setSplit").dataset.current = r.split_media ? "1" : "0";
    $("setDefaultSource").value = c.default_source || "";
    $("setDelSrc").checked = c.delete_source_default;
    $("setVideos").checked = c.include_videos;
    $("setSkipPng").checked = c.skip_png;
    $("setBackupEvery").value = String(c.backup_every_months);
    $("setHealthEvery").value = String(c.health_every_months);
    $("setDistance").value = String(c.dupe_distance);
    $("setTheme").value = c.theme;
    renderChips();
    const a = r.about;
    $("aboutTable").innerHTML = [["Version", a.version], ["Program", a.program], ["Settings file", a.settings_file],
      ["Log file", a.log_file || "—"]].map(([k, v]) => `<tr><th>${k}</th><td class="mono small">${esc(v)}</td></tr>`).join("");
    $("openLog").disabled = !a.log_file;
  });
}
function renderChips() {
  const labels = settingsCache?.labels || [];
  $("labelChips").innerHTML = labels.length
    ? labels.map((l, i) => `<span class="chip">${esc(l)}<button title="Remove" data-i="${i}">×</button></span>`).join("")
    : `<span class="muted small">None yet.</span>`;
  $("labelChips").querySelectorAll("button").forEach((b) => (b.onclick = async () => {
    const next = labels.filter((_, i) => i !== +b.dataset.i);
    await saveSetting({ labels: next });
    renderChips();
  }));
}
$("addLabel").onclick = async () => {
  const v = $("newLabel").value.trim();
  if (!v) return;
  const labels = (settingsCache?.labels || []).filter((l) => l !== v);
  await saveSetting({ labels: [...labels, v] });
  $("newLabel").value = "";
  renderChips();
};
$("newLabel").addEventListener("keydown", (e) => { if (e.key === "Enter") $("addLabel").onclick(); });
$("setDefaultSource").addEventListener("change", () => saveSetting({ default_source: $("setDefaultSource").value }));
$("browseDefaultSource").onclick = () => safely(async () => {
  const r = await api("/api/browse", { title: "Choose your Processing folder" });
  if (r.path) { $("setDefaultSource").value = r.path; saveSetting({ default_source: r.path }); }
});
$("setDelSrc").onchange = () => { $("delSrc").checked = $("setDelSrc").checked; saveSetting({ delete_source_default: $("setDelSrc").checked }); };
$("setVideos").onchange = () => saveSetting({ include_videos: $("setVideos").checked });
$("setSkipPng").onchange = () => saveSetting({ skip_png: $("setSkipPng").checked });
$("setBackupEvery").onchange = () => saveSetting({ backup_every_months: +$("setBackupEvery").value });
$("setHealthEvery").onchange = () => saveSetting({ health_every_months: +$("setHealthEvery").value });
$("setDistance").onchange = () => { $("distance").value = $("setDistance").value; saveSetting({ dupe_distance: +$("setDistance").value }); };
$("setTheme").onchange = () => saveSetting({ theme: $("setTheme").value });
$("applyLayout").onclick = () => safely(async () => {
  const layout = $("setLayout").value;
  const split = $("setSplit").checked;
  if (layout === $("setLayout").dataset.current && (split ? "1" : "0") === $("setSplit").dataset.current)
    return toast("That's already the layout.");
  const label = $("setLayout").selectedOptions[0].textContent + (split ? " \\ Pictures, Videos, Live Photo clips" : "");
  if (!confirm(`Move every photo on the drive into the new folders (${label})?\n\nNothing is deleted or copied, only moved. ` +
    "It can take a while on a large backup. If you use a second copy, update it afterwards.")) return;
  await api("/api/layout", { layout, split_media: split });
  $("setLayout").dataset.current = layout;
  $("setSplit").dataset.current = split ? "1" : "0";
  watchJob();
});
$("openLog").onclick = () => safely(() => api("/api/open-log", {}));
$("resetSettings").onclick = () => safely(async () => {
  if (!confirm("Put all settings back to their defaults? Your backup drive, names and photos are kept.")) return;
  await api("/api/settings/reset", {});
  refresh.defaultsSet = false;
  await refresh();
  loadSettings();
  toast("Settings reset.");
});

// ---------------------------------------------------------------- drag and drop a folder
// The desktop app passes the dropped folder's path to rbDropped. A browser can't see where a dropped
// folder is, so there we only explain what to do instead.
let dragDepth = 0;
const isFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
window.addEventListener("dragenter", (e) => { if (!isFiles(e)) return; e.preventDefault(); dragDepth++; $("dropZone").classList.remove("hidden"); });
window.addEventListener("dragleave", (e) => { if (!isFiles(e)) return; if (--dragDepth <= 0) { dragDepth = 0; $("dropZone").classList.add("hidden"); } });
window.addEventListener("dragover", (e) => { if (isFiles(e)) e.preventDefault(); });
window.addEventListener("drop", (e) => {
  if (!isFiles(e)) return;
  e.preventDefault();
  dragDepth = 0;
  $("dropZone").classList.add("hidden");
  if (state?.mode !== "window") toast("Dropping folders only works in the app window. Use Browse… instead.", true);
});
window.rbDropped = (paths) => {
  $("dropZone").classList.add("hidden");
  if (!paths || !paths.length) return;
  showTab("import");
  $("srcPath").value = paths[0];
  if (paths.length > 1) toast("Several items dropped; using the first. Drop one folder at a time.", true);
  previewSrc();
};

// ---------------------------------------------------------------- quit (browser mode only)
$("quitBtn").onclick = () => safely(async () => {
  const busy = state?.job && !state.job.finished;
  if (busy && !confirm("A task is still running. Stop it and quit? Files already copied are kept.")) return;
  await api("/api/quit", {});
  document.body.innerHTML = '<div class="closed">Rainbarrel is closed. You can close this tab.</div>';
});

// ---------------------------------------------------------------- start
safely(refresh);

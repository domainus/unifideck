"""Single-file dark Web UI for managing the Unifideck Self-Hosted Store."""

from __future__ import annotations

import html


def render_ui_html(store_name: str, auth_required: bool) -> str:
    safe_name = html.escape(store_name)
    auth_flag = "true" if auth_required else "false"
    auth_display = "inline-block" if auth_required else "none"
    return (
        _UI_TEMPLATE.replace("__STORE_NAME__", safe_name)
        .replace("__AUTH_FLAG__", auth_flag)
        .replace("__AUTH_DISPLAY__", auth_display)
    )


_UI_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>__STORE_NAME__</title>
<style>
  :root {
    --bg: #0e141b; --surface: #16202d; --card: #1b2838; --border: #2a475e;
    --text: #e5eef7; --muted: #8f98a0; --accent: #66c0f4; --ok: #5ba32b;
    --warn: #d9a036; --err: #d9534f;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); }
  header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding: 16px 24px; background: var(--surface); border-bottom: 1px solid var(--border); }
  h1 { margin: 0; font-size: 20px; display: flex; align-items: center; gap: 10px; }
  .badge { font-size: 12px; padding: 2px 8px; border-radius: 999px; background: #23384d; color: var(--accent); }
  .badge.ok { background: rgba(91,163,43,.2); color: #8fd14f; }
  .badge.err { background: rgba(217,83,79,.2); color: #ff8a86; }
  .toolbar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  button, input, textarea, select { font: inherit; color: var(--text); background: #0f1722; border: 1px solid var(--border); border-radius: 6px; padding: 8px 12px; }
  button { cursor: pointer; background: #243b53; border-color: #36577a; }
  button.primary { background: #1a9fff; border-color: #1a9fff; color: #08121c; font-weight: 600; }
  button.danger { background: #6b2323; border-color: #8f3131; }
  main { max-width: 1280px; margin: 0 auto; padding: 24px; }
  .tabs { display: flex; gap: 8px; margin-bottom: 20px; }
  .tabs button.active { background: var(--accent); color: #08121c; font-weight: 600; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 18px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; display: flex; flex-direction: column; }
  .cover { width: 100%; aspect-ratio: 2/3; object-fit: cover; background: #0c1219; display: block; }
  .card-body { padding: 14px; display: flex; flex-direction: column; gap: 8px; flex: 1; }
  .title { font-size: 16px; font-weight: 600; margin: 0; }
  .meta { font-size: 12px; color: var(--muted); }
  .desc { font-size: 13px; color: #c7d5e0; line-height: 1.45; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
  .chips { display: flex; flex-wrap: wrap; gap: 4px; }
  .chip { font-size: 11px; padding: 2px 7px; border-radius: 4px; background: #23384d; color: #b7d7f0; }
  .err-list { margin: 0; padding-left: 18px; font-size: 12px; color: #ff9a96; }
  .card-actions { display: flex; gap: 8px; margin-top: auto; padding-top: 8px; }
  .panel { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 18px; }
  dialog { background: var(--surface); color: var(--text); border: 1px solid var(--border); border-radius: 12px; width: min(760px, 95vw); max-height: 90vh; overflow: auto; padding: 20px; }
  dialog::backdrop { background: rgba(0,0,0,.7); }
  .form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .full { grid-column: 1 / -1; }
  label { display: flex; flex-direction: column; gap: 5px; font-size: 12px; color: var(--muted); }
  pre { background: #0b1016; padding: 14px; border-radius: 8px; overflow: auto; font-size: 12px; line-height: 1.45; }
  .status { font-size: 13px; color: var(--accent); margin-top: 8px; min-height: 18px; }
  @media (max-width: 640px) { .form-grid { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<header>
  <h1>__STORE_NAME__ <span class="badge ok" id="validBadge">0 published</span> <span class="badge err" id="invalidBadge" style="display:none">0 incomplete</span></h1>
  <div class="toolbar">
    <input id="tokenInput" type="password" placeholder="API Token (if enabled)" style="width:210px;display:__AUTH_DISPLAY__" />
    <button onclick="saveToken()" style="display:__AUTH_DISPLAY__">Set Token</button>
    <button class="primary" onclick="openEditor()">+ Add Game</button>
    <button onclick="refresh()">Refresh</button>
  </div>
</header>
<main>
  <div class="tabs">
    <button id="tabPublished" class="active" onclick="showTab('published')">Published</button>
    <button id="tabIncomplete" onclick="showTab('incomplete')">Incomplete / Drafts</button>
    <button id="tabAgent" onclick="showTab('agent')">API &amp; Agent Guide</button>
  </div>
  <section id="viewPublished" class="grid"></section>
  <section id="viewIncomplete" class="grid" style="display:none"></section>
  <section id="viewAgent" class="panel" style="display:none">
    <h3>Agent-First Management</h3>
    <p class="meta">Every game is a plain folder in <code>/data/games/&lt;slug&gt;/</code> with <code>game.json</code>, artwork, and <code>files/</code>. Manage games directly on disk or through the JSON API below.</p>
    <pre id="agentSnippet"></pre>
    <h4>Manifest JSON Schema (<code>GET /api/v1/schema</code>)</h4>
    <pre id="schemaView">Loading...</pre>
  </section>
</main>

<dialog id="editorDialog">
  <h2 id="editorTitle" style="margin-top:0">Add Game</h2>
  <form id="gameForm" onsubmit="saveGame(event)">
    <div class="form-grid">
      <label>Slug (ID) *<input name="id" required pattern="[a-z0-9][a-z0-9._-]*" placeholder="my-freeware-game" /></label>
      <label>Title *<input name="title" required placeholder="My Freeware Game" /></label>
      <label class="full">Description * (min 10 chars)<textarea name="description" rows="4" required placeholder="Full description shown in Steam's Game Info panel..."></textarea></label>
      <label>Developer<input name="developer" placeholder="Indie Dev" /></label>
      <label>Publisher<input name="publisher" placeholder="Freeware / Circle" /></label>
      <label>Release Date<input name="release_date" placeholder="2026-01-15" /></label>
      <label>Version<input name="version" placeholder="1.0.0" /></label>
      <label>Genres (comma-separated)<input name="genres" placeholder="RPG, Adventure" /></label>
      <label>Tags (comma-separated)<input name="tags" placeholder="Freeware, Indie" /></label>
      <label>Homepage URL<input name="homepage" placeholder="https://example.org/game" /></label>
      <label>Executable Hint (optional)<input name="exe_hint" placeholder="Game.exe" /></label>
      <label>Runtime Hint<select name="runtime">
        <option value="">Auto-detect</option>
        <option value="proton">Proton (Windows)</option>
        <option value="native">Native Linux/macOS</option>
        <option value="rpgmaker_vxace">RPG Maker VX Ace</option>
        <option value="rpgmaker_vx">RPG Maker VX</option>
        <option value="rpgmaker_xp">RPG Maker XP</option>
        <option value="rpgmaker_2003">RPG Maker 2003</option>
        <option value="rpgmaker_2000">RPG Maker 2000</option>
      </select></label>
      <label>Platforms (comma-separated)<input name="platforms" value="windows" placeholder="windows, linux" /></label>
      <label style="flex-direction:row;align-items:center;gap:8px;margin-top:20px">
        <input type="checkbox" name="jp_compat" style="width:auto" /> Enable Japanese locale / Shift-JIS compat
      </label>

      <div class="full" style="border-top:1px solid var(--border);padding-top:12px;margin-top:4px">
        <strong>Artwork</strong> <span class="meta">(Cover is required; upload file or paste image URL)</span>
      </div>
      <label>Cover File *<input type="file" id="art_cover_file" accept="image/png,image/jpeg,image/webp" /></label>
      <label>or Cover URL<input id="art_cover_url" placeholder="https://.../cover.jpg" /></label>
      <label>Hero File<input type="file" id="art_hero_file" accept="image/png,image/jpeg,image/webp" /></label>
      <label>or Hero URL<input id="art_hero_url" placeholder="https://.../hero.jpg" /></label>
      <label>Wide Grid File<input type="file" id="art_grid_wide_file" accept="image/png,image/jpeg,image/webp" /></label>
      <label>or Wide Grid URL<input id="art_grid_wide_url" placeholder="https://.../wide.jpg" /></label>
      <label>Logo PNG File<input type="file" id="art_logo_file" accept="image/png" /></label>
      <label>or Logo PNG URL<input id="art_logo_url" placeholder="https://.../logo.png" /></label>
      <label>Icon File<input type="file" id="art_icon_file" accept="image/png,image/jpeg,image/webp" /></label>
      <label>or Icon URL<input id="art_icon_url" placeholder="https://.../icon.png" /></label>

      <div class="full" style="border-top:1px solid var(--border);padding-top:12px;margin-top:4px">
        <strong>Game Archive(s) *</strong> <span class="meta">(.zip, .7z, .tar.gz, .rar, .exe, .AppImage)</span>
      </div>
      <label class="full"><input type="file" id="archiveFiles" multiple /></label>
    </div>
    <div class="status" id="editorStatus"></div>
    <div style="display:flex;justify-content:flex-end;gap:10px;margin-top:14px">
      <button type="button" onclick="closeEditor()">Cancel</button>
      <button type="submit" class="primary">Save &amp; Upload</button>
    </div>
  </form>
</dialog>

<script>
const AUTH_REQUIRED = __AUTH_FLAG__;
let ALL_GAMES = [];
const tokenKey = "unifideck_store_token";
document.getElementById("tokenInput").value = localStorage.getItem(tokenKey) || "";

function authHeaders() {
  const t = localStorage.getItem(tokenKey) || "";
  return t ? { "Authorization": "Bearer " + t } : {};
}
function saveToken() {
  localStorage.setItem(tokenKey, document.getElementById("tokenInput").value.trim());
  refresh();
}
function fmtSize(n) {
  if (!n) return "0 B";
  const u = ["B","KB","MB","GB"]; let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return n.toFixed(i ? 1 : 0) + " " + u[i];
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]);
}
function showTab(name) {
  for (const t of ["published","incomplete","agent"]) {
    document.getElementById("view" + t[0].toUpperCase() + t.slice(1)).style.display = t === name ? (t === "agent" ? "block" : "grid") : "none";
    document.getElementById("tab" + t[0].toUpperCase() + t.slice(1)).classList.toggle("active", t === name);
  }
}
async function refresh() {
  const res = await fetch("/api/v1/validation", { headers: authHeaders() });
  if (res.status === 401) {
    document.getElementById("viewPublished").innerHTML = '<div class="panel">Authentication required. Enter your API token above.</div>';
    return;
  }
  const data = await res.json();
  const valid = data.valid || [];
  const invalid = data.invalid || [];
  ALL_GAMES = [...valid, ...invalid];
  document.getElementById("validBadge").textContent = valid.length + " published";
  const invBadge = document.getElementById("invalidBadge");
  invBadge.textContent = invalid.length + " incomplete";
  invBadge.style.display = invalid.length ? "inline-block" : "none";
  renderCards("viewPublished", valid, false);
  renderCards("viewIncomplete", invalid, true);
  renderAgentGuide();
}
function renderCards(elId, list, isInvalid) {
  const el = document.getElementById(elId);
  if (!list.length) {
    el.innerHTML = '<div class="panel">' + (isInvalid ? "No incomplete games." : "No published games yet. Click + Add Game or drop a folder into /data/games/.") + '</div>';
    return;
  }
  el.innerHTML = list.map(g => {
    const cover = g.artwork && g.artwork.cover ? `<img class="cover" src="${esc(g.artwork.cover)}?v=${esc(g.revision)}" alt="${esc(g.title || g.id)}" />` : '<div class="cover" style="display:grid;place-items:center;color:#556">No Cover</div>';
    const chips = (g.genres || []).map(x => `<span class="chip">${esc(x)}</span>`).join("");
    const errs = isInvalid && g.errors ? `<ul class="err-list">${g.errors.map(e => `<li>${esc(e)}</li>`).join("")}</ul>` : "";
    return `<article class="card">${cover}<div class="card-body">
      <h3 class="title">${esc(g.title || g.id)}</h3>
      <div class="meta">${esc(g.id)} · ${esc(g.version || "v1")} · ${fmtSize(g.total_size)}</div>
      <div class="chips">${chips}</div>
      <div class="desc">${esc(g.description || "")}</div>
      ${errs}
      <div class="card-actions">
        <button onclick="openEditor('${esc(g.id)}')">Edit</button>
        <button class="danger" onclick="deleteGame('${esc(g.id)}')">Delete</button>
      </div>
    </div></article>`;
  }).join("");
}
async function renderAgentGuide() {
  const base = location.origin;
  document.getElementById("agentSnippet").textContent =
`# 1. Create or update game metadata
curl -X PUT "${base}/api/v1/games/my-game" \\\\
  -H "Content-Type: application/json" \\\\
  -d '{"title":"My Freeware Game","description":"Full description here...","developer":"Studio","genres":["RPG"],"version":"1.0.0"}'

# 2. Attach cover artwork (from URL or local file)
curl -X POST "${base}/api/v1/games/my-game/artwork/cover" \\\\
  -H "Content-Type: application/json" \\\\
  -d '{"url":"https://example.org/cover.jpg"}'

# 3. Stream-upload archive (handles multi-GB files)
curl -X PUT "${base}/api/v1/games/my-game/files/my-game-1.0.zip" --upload-file ./my-game-1.0.zip

# 4. Verify published status
curl "${base}/api/v1/games/my-game"`;
  try {
    const s = await fetch("/api/v1/schema", { headers: authHeaders() }).then(r => r.json());
    document.getElementById("schemaView").textContent = JSON.stringify(s, null, 2);
  } catch {}
}
function openEditor(id) {
  const dlg = document.getElementById("editorDialog");
  const form = document.getElementById("gameForm");
  form.reset();
  document.getElementById("editorStatus").textContent = "";
  const existing = id ? ALL_GAMES.find(g => g.id === id) : null;
  document.getElementById("editorTitle").textContent = existing ? "Edit: " + existing.id : "Add Game";
  form.id.readOnly = Boolean(existing);
  if (existing) {
    form.id.value = existing.id || "";
    form.title.value = existing.title || "";
    form.description.value = existing.description || "";
    form.developer.value = existing.developer || "";
    form.publisher.value = existing.publisher || "";
    form.release_date.value = existing.release_date || "";
    form.version.value = existing.version || "";
    form.genres.value = (existing.genres || []).join(", ");
    form.tags.value = (existing.tags || []).join(", ");
    form.homepage.value = existing.homepage || "";
    form.exe_hint.value = existing.exe_hint || "";
    form.runtime.value = existing.runtime || "";
    form.platforms.value = (existing.platforms || ["windows"]).join(", ");
    form.jp_compat.checked = Boolean(existing.jp_compat);
  }
  dlg.showModal();
}
function closeEditor() { document.getElementById("editorDialog").close(); }
async function saveGame(ev) {
  ev.preventDefault();
  const form = ev.target;
  const st = document.getElementById("editorStatus");
  const slug = form.id.value.trim();
  const splitList = s => s.split(",").map(x => x.trim()).filter(Boolean);
  const payload = {
    id: slug,
    title: form.title.value.trim(),
    description: form.description.value.trim(),
    developer: form.developer.value.trim(),
    publisher: form.publisher.value.trim(),
    release_date: form.release_date.value.trim(),
    version: form.version.value.trim(),
    genres: splitList(form.genres.value),
    tags: splitList(form.tags.value),
    homepage: form.homepage.value.trim(),
    exe_hint: form.exe_hint.value.trim(),
    runtime: form.runtime.value.trim(),
    platforms: splitList(form.platforms.value),
    jp_compat: form.jp_compat.checked,
  };
  st.textContent = "Saving metadata...";
  const r = await fetch(`/api/v1/games/${encodeURIComponent(slug)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify(payload),
  });
  if (!r.ok) { st.textContent = "Metadata error: " + await r.text(); return; }

  for (const kind of ["cover","hero","grid_wide","logo","icon"]) {
    const fileInput = document.getElementById(`art_${kind}_file`);
    const urlInput = document.getElementById(`art_${kind}_url`);
    if (fileInput.files && fileInput.files[0]) {
      st.textContent = `Uploading ${kind} artwork...`;
      const fd = new FormData(); fd.append("file", fileInput.files[0]);
      const ar = await fetch(`/api/v1/games/${encodeURIComponent(slug)}/artwork/${kind}`, { method: "POST", headers: authHeaders(), body: fd });
      if (!ar.ok) { st.textContent = `${kind} upload failed: ` + await ar.text(); return; }
    } else if (urlInput.value.trim()) {
      st.textContent = `Fetching ${kind} from URL...`;
      const ar = await fetch(`/api/v1/games/${encodeURIComponent(slug)}/artwork/${kind}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders() },
        body: JSON.stringify({ url: urlInput.value.trim() }),
      });
      if (!ar.ok) { st.textContent = `${kind} fetch failed: ` + await ar.text(); return; }
    }
  }

  const archives = document.getElementById("archiveFiles").files;
  for (const file of archives) {
    st.textContent = `Uploading ${file.name} (${fmtSize(file.size)})...`;
    const ur = await fetch(`/api/v1/games/${encodeURIComponent(slug)}/files/${encodeURIComponent(file.name)}`, {
      method: "PUT",
      headers: authHeaders(),
      body: file,
    });
    if (!ur.ok) { st.textContent = `File upload failed: ` + await ur.text(); return; }
  }
  closeEditor();
  refresh();
}
async function deleteGame(slug) {
  if (!confirm(`Delete "${slug}" and all its files from the store?`)) return;
  await fetch(`/api/v1/games/${encodeURIComponent(slug)}`, { method: "DELETE", headers: authHeaders() });
  refresh();
}
refresh();
</script>
</body>
</html>
"""

"""dashboard.py - Phase 2

Local Flask review interface. Shows clips with status 'pending_review', plays
each variant, and records approve / reject / edit decisions with tags into the
decisions table. Every decision is the training data for learning_agent.py.

Run:
    python dashboard.py
Then open http://localhost:5000

Notes:
    - Serves video/thumbnail files straight from processed/ (read-only).
    - "Approve" flips the clip to 'approved'; "Reject" to 'rejected'.
    - Tags are free-form chips plus quick presets (strong hook, too long, etc.).
    - The transformation reminder is shown on every approve: straight re-uploads
      don't monetize - add UH captions/commentary before posting (Phase 4).
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path

from flask import Flask, abort, jsonify, render_template_string, request, send_file

from config_loader import get_settings, project_root, resolve
import db
import ingest
import learning_agent

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024 * 1024  # 4 GB uploads

# In-memory job tracker for uploads being processed in the background.
JOBS: dict[str, dict] = {}

QUICK_TAGS = [
    "strong hook", "weak hook", "too long", "too short", "great pacing",
    "slow start", "wrong music", "clean cut", "needs caption", "on brand",
]


def _pending():
    conn = db.connect()
    try:
        rows = conn.execute(
            """
            SELECT c.*, v.title AS video_title, v.channel AS channel, s.name AS source_name
            FROM clips c
            LEFT JOIN videos v ON c.video_id = v.id
            LEFT JOIN sources s ON c.source_id = s.id
            WHERE c.status = 'pending_review'
            ORDER BY c.created_at
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _counts():
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM clips GROUP BY status"
        ).fetchall()
        return {r["status"]: r["n"] for r in rows}
    finally:
        conn.close()


@app.route("/")
def index():
    clips = _pending()
    try:
        flags = learning_agent.flag_map()
    except Exception:  # noqa: BLE001 - never let scoring break the review page
        flags = {}
    for c in clips:
        try:
            c["variants"] = json.loads(c.get("variant_paths") or "{}")
        except json.JSONDecodeError:
            c["variants"] = {}
        f = flags.get(c["id"], {})
        c["confidence"] = f.get("confidence")
        c["flag"] = f.get("flag")
    # Show the clips the agent is most confident about first.
    clips.sort(key=lambda c: (c["confidence"] is None, -(c["confidence"] or 0)))
    return render_template_string(
        PAGE, clips=clips, counts=_counts(), quick_tags=QUICK_TAGS,
        brand=get_settings()["brand"],
    )


def _safe_media(rel_or_abs: str) -> Path:
    """Only allow serving files that live under the project's processed/ dir."""
    processed = (project_root() / get_settings()["paths"]["processed"]).resolve()
    p = Path(rel_or_abs).resolve()
    if processed not in p.parents and p != processed:
        abort(403)
    if not p.exists():
        abort(404)
    return p


@app.route("/media")
def media():
    path = request.args.get("path", "")
    return send_file(_safe_media(path))


def _run_ingest_job(job_id: str, tmp_path: Path, title: str, auto_post: bool):
    JOBS[job_id] = {"status": "processing", "title": title, "clips": 0}
    try:
        result = ingest.ingest_file(str(tmp_path), title=title, auto_post=auto_post)
        JOBS[job_id] = {"status": "done", "title": title,
                        "clips": result["clips"], "queued": result["queued"]}
    except Exception as exc:  # noqa: BLE001 - surface failures to the UI
        JOBS[job_id] = {"status": "error", "title": title, "error": str(exc)}
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


@app.route("/upload", methods=["POST"])
def upload():
    """Accept a dropped video file and process it into clips in the background."""
    file = request.files.get("video")
    if not file or not file.filename:
        abort(400)
    auto_post = request.form.get("auto_post") == "1"
    title = (request.form.get("title") or Path(file.filename).stem).strip()

    incoming = resolve("downloads") / "_incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    suffix = Path(file.filename).suffix.lower() or ".mp4"
    tmp_path = incoming / f"{uuid.uuid4().hex}{suffix}"
    file.save(tmp_path)

    job_id = uuid.uuid4().hex[:10]
    JOBS[job_id] = {"status": "queued", "title": title, "clips": 0}
    threading.Thread(target=_run_ingest_job, args=(job_id, tmp_path, title, auto_post),
                     daemon=True).start()
    return jsonify({"job_id": job_id})


@app.route("/job/<job_id>")
def job_status(job_id: str):
    return jsonify(JOBS.get(job_id, {"status": "unknown"}))


@app.route("/decide", methods=["POST"])
def decide():
    data = request.get_json(force=True)
    clip_id = int(data["clip_id"])
    decision = data["decision"]
    if decision not in ("approved", "rejected", "edited"):
        abort(400)
    tags = data.get("tags", [])
    notes = data.get("notes", "")

    conn = db.connect()
    try:
        clip = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        if not clip:
            abort(404)
        conn.execute(
            """
            INSERT INTO decisions
                (clip_id, decision, tags, length_seconds, hook_type, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (clip_id, decision, json.dumps(tags), clip["length_seconds"],
             clip["hook_text"], notes),
        )
        new_status = "approved" if decision != "rejected" else "rejected"
        conn.execute("UPDATE clips SET status = ? WHERE id = ?", (new_status, clip_id))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.route("/recut", methods=["POST"])
def recut():
    """Re-render a single clip with a new trim / hook (the Edit action)."""
    import processor
    data = request.get_json(force=True)
    clip_id = int(data["clip_id"])

    def _job(job_id):
        JOBS[job_id] = {"status": "processing", "title": f"recut clip {clip_id}"}
        try:
            res = processor.recut_clip(
                clip_id,
                new_start=data.get("start"),
                new_end=data.get("end"),
                new_hook=data.get("hook"),
            )
            JOBS[job_id] = {"status": "done" if res["ok"] else "error",
                            "title": f"recut clip {clip_id}",
                            "error": res.get("error"), "clips": 0}
        except Exception as exc:  # noqa: BLE001
            JOBS[job_id] = {"status": "error", "title": f"recut clip {clip_id}", "error": str(exc)}

    job_id = uuid.uuid4().hex[:10]
    JOBS[job_id] = {"status": "queued"}
    threading.Thread(target=_job, args=(job_id,), daemon=True).start()
    return jsonify({"job_id": job_id})


PAGE = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Uncommon Hours - Clip Review</title>
<style>
  :root { --brand: {{ brand.primary_color }}; }
  * { box-sizing: border-box; }
  body { margin:0; background:#0d0d0f; color:#f2f2f2; font-family:-apple-system,Segoe UI,Roboto,sans-serif; }
  header { padding:16px 24px; border-bottom:1px solid #222; display:flex; align-items:center; gap:20px; position:sticky; top:0; background:#0d0d0f; z-index:5; }
  header h1 { font-size:18px; margin:0; letter-spacing:1px; }
  header .brand { color:var(--brand); font-weight:700; }
  .counts { margin-left:auto; font-size:13px; color:#999; display:flex; gap:16px; }
  .counts b { color:#f2f2f2; }
  .grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(320px,1fr)); gap:20px; padding:24px; }
  .card { background:#161619; border:1px solid #242428; border-radius:12px; overflow:hidden; display:flex; flex-direction:column; position:relative; }
  .flag { position:absolute; top:8px; left:8px; z-index:2; font-size:10px; font-weight:700; letter-spacing:.5px; text-transform:uppercase; padding:4px 8px; border-radius:6px; }
  .flag-ready { background:#1f8f4e; color:#fff; }
  .flag-needs-your-eyes { background:#c98a2b; color:#000; }
  .flag-likely-reject { background:#7a2b2b; color:#fff; }
  .card video { width:100%; background:#000; aspect-ratio:9/16; object-fit:contain; }
  .card .body { padding:14px; display:flex; flex-direction:column; gap:10px; }
  .meta { font-size:12px; color:#8a8a90; line-height:1.5; }
  .meta .title { color:#e8e8ea; font-weight:600; font-size:13px; }
  .variants { display:flex; gap:6px; flex-wrap:wrap; }
  .variants button { font-size:11px; padding:3px 8px; border-radius:6px; border:1px solid #333; background:#1e1e22; color:#bbb; cursor:pointer; }
  .variants button.active { border-color:var(--brand); color:var(--brand); }
  .tags { display:flex; gap:6px; flex-wrap:wrap; }
  .tag { font-size:11px; padding:4px 9px; border-radius:14px; border:1px solid #333; background:#1a1a1e; color:#aaa; cursor:pointer; user-select:none; }
  .tag.on { background:var(--brand); color:#000; border-color:var(--brand); }
  .actions { display:flex; gap:8px; margin-top:4px; }
  .actions button { flex:1; padding:10px; border:none; border-radius:8px; font-weight:600; cursor:pointer; }
  .approve { background:#1f8f4e; color:#fff; }
  .reject { background:#333; color:#eee; }
  .edit { background:#26364a; color:#cfe0f5; flex:0 0 64px; }
  .editbox { display:flex; flex-direction:column; gap:8px; padding:10px; background:#101013; border:1px solid #242428; border-radius:8px; }
  .editrow { display:flex; gap:10px; }
  .editbox label { font-size:11px; color:#8a8a90; display:flex; flex-direction:column; gap:3px; flex:1; }
  .editbox input { background:#1a1a1e; border:1px solid #333; color:#eee; border-radius:6px; padding:6px; font-size:13px; }
  .save { background:var(--brand); color:#000; border:none; border-radius:8px; padding:9px; font-weight:600; cursor:pointer; }
  .note { color:#c98a2b; font-size:11px; margin-top:6px; }
  .empty { text-align:center; color:#666; padding:80px 20px; }
  .done { opacity:0.35; pointer-events:none; }
  .dropzone { margin:24px; padding:32px; border:2px dashed #333; border-radius:14px; text-align:center; color:#8a8a90; transition:.15s; cursor:pointer; }
  .dropzone.hot { border-color:var(--brand); color:var(--brand); background:#161311; }
  .dropzone h2 { margin:0 0 6px; font-size:16px; color:#e8e8ea; }
  .dropctl { display:flex; gap:16px; justify-content:center; align-items:center; margin-top:12px; font-size:13px; }
  .dropctl label { display:flex; gap:6px; align-items:center; cursor:pointer; }
  #jobs { margin:0 24px; }
  .job { background:#161619; border:1px solid #242428; border-radius:8px; padding:10px 14px; margin-bottom:8px; font-size:13px; display:flex; gap:10px; align-items:center; }
  .job .spin { width:12px; height:12px; border:2px solid #333; border-top-color:var(--brand); border-radius:50%; animation:spin 1s linear infinite; }
  @keyframes spin { to { transform:rotate(360deg); } }
</style>
</head>
<body>
<header>
  <h1><span class="brand">UNCOMMON HOURS</span> - Clip Review</h1>
  <div class="counts">
    <span>pending <b>{{ counts.get('pending_review', 0) }}</b></span>
    <span>approved <b>{{ counts.get('approved', 0) }}</b></span>
    <span>rejected <b>{{ counts.get('rejected', 0) }}</b></span>
    <span>posted <b>{{ counts.get('posted', 0) }}</b></span>
  </div>
</header>

<div class="dropzone" id="drop" onclick="document.getElementById('file').click()">
  <h2>Drag a video here to cut it into clips</h2>
  <div>or click to choose a file &middot; your own long-form video is the safest input</div>
  <div class="dropctl" onclick="event.stopPropagation()">
    <label><input type="checkbox" id="autopost"> Auto-post after cutting (TikTok + Shorts)</label>
  </div>
  <input type="file" id="file" accept="video/*" style="display:none" onchange="uploadFiles(this.files)">
</div>
<div id="jobs"></div>

{% if not clips %}
  <div class="empty">
    <h2>Queue is empty</h2>
    <p>Run <code>python downloader.py</code> then <code>python processor.py</code> to fill the queue.</p>
  </div>
{% else %}
<div class="grid">
  {% for c in clips %}
  <div class="card" id="card-{{ c.id }}">
    {% if c.flag %}
    <div class="flag flag-{{ c.flag|replace(' ','-') }}">
      {{ c.flag }}{% if c.confidence is not none %} &middot; {{ (c.confidence*100)|int }}%{% endif %}
    </div>
    {% endif %}
    <video id="vid-{{ c.id }}" controls preload="metadata"
           poster="/media?path={{ c.thumbnail_path|urlencode }}"
           src="/media?path={{ c.master_path|urlencode }}"></video>
    <div class="body">
      <div class="meta">
        <div class="title">{{ c.hook_text or c.video_title or 'Untitled clip' }}</div>
        {{ c.source_name or c.channel or 'unknown source' }} &middot;
        clip #{{ c.seq }} &middot; {{ '%.0f'|format(c.length_seconds or 0) }}s
      </div>
      <div class="variants" data-clip="{{ c.id }}">
        <button class="active" onclick="setSrc({{ c.id }}, '{{ c.master_path|urlencode }}', this)">master</button>
        {% for name, path in c.variants.items() %}
        <button onclick="setSrc({{ c.id }}, '{{ path|urlencode }}', this)">{{ name }}</button>
        {% endfor %}
      </div>
      <div class="tags" data-clip="{{ c.id }}">
        {% for t in quick_tags %}
        <span class="tag" onclick="toggleTag(this)">{{ t }}</span>
        {% endfor %}
      </div>
      <div class="actions">
        <button class="approve" onclick="decide({{ c.id }}, 'approved')">Approve</button>
        <button class="reject" onclick="decide({{ c.id }}, 'rejected')">Reject</button>
        <button class="edit" onclick="toggleEdit({{ c.id }})">Edit</button>
      </div>
      <div class="editbox" id="edit-{{ c.id }}" style="display:none">
        <div class="editrow">
          <label>start <input type="number" step="0.5" id="start-{{ c.id }}" value="{{ '%.1f'|format(c.start_seconds or 0) }}"></label>
          <label>end <input type="number" step="0.5" id="end-{{ c.id }}" value="{{ '%.1f'|format(c.end_seconds or 0) }}"></label>
        </div>
        <input type="text" id="hook-{{ c.id }}" value="{{ c.hook_text or '' }}" placeholder="hook headline">
        <button class="save" onclick="recut({{ c.id }})">Save &amp; re-render</button>
      </div>
      <div class="note">Before posting: add UH captions / commentary. Straight re-uploads don't monetize.</div>
    </div>
  </div>
  {% endfor %}
</div>
{% endif %}

<script>
const drop = document.getElementById('drop');
['dragenter','dragover'].forEach(e => drop.addEventListener(e, ev => {
  ev.preventDefault(); drop.classList.add('hot');
}));
['dragleave','drop'].forEach(e => drop.addEventListener(e, ev => {
  ev.preventDefault(); drop.classList.remove('hot');
}));
drop.addEventListener('drop', ev => uploadFiles(ev.dataTransfer.files));

async function uploadFiles(files) {
  const autopost = document.getElementById('autopost').checked;
  for (const f of files) {
    if (!f.type.startsWith('video/')) continue;
    const fd = new FormData();
    fd.append('video', f);
    fd.append('title', f.name.replace(/\\.[^.]+$/, ''));
    fd.append('auto_post', autopost ? '1' : '0');
    const row = addJob(f.name);
    const res = await fetch('/upload', {method:'POST', body: fd});
    const {job_id} = await res.json();
    pollJob(job_id, row, f.name);
  }
}
function addJob(name) {
  const el = document.createElement('div');
  el.className = 'job';
  el.innerHTML = '<div class="spin"></div><span>' + name + ' - uploading...</span>';
  document.getElementById('jobs').appendChild(el);
  return el;
}
async function pollJob(id, row, name) {
  const res = await fetch('/job/' + id);
  const j = await res.json();
  if (j.status === 'done') {
    row.innerHTML = '&#10003; ' + name + ' - ' + j.clips + ' clip(s) cut' +
      (j.queued ? ', ' + j.queued + ' queued to post' : '') + ' &middot; refresh to review';
    return;
  }
  if (j.status === 'error') {
    row.innerHTML = '&#10007; ' + name + ' - ' + (j.error || 'failed');
    return;
  }
  row.querySelector('span').textContent = name + ' - ' + j.status + '...';
  setTimeout(() => pollJob(id, row, name), 2000);
}

function setSrc(id, path, btn) {
  const v = document.getElementById('vid-' + id);
  v.src = '/media?path=' + path;
  v.play().catch(()=>{});
  btn.parentNode.querySelectorAll('button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
}
function toggleTag(el) { el.classList.toggle('on'); }
function toggleEdit(id) {
  const box = document.getElementById('edit-' + id);
  box.style.display = box.style.display === 'none' ? 'flex' : 'none';
}
async function recut(id) {
  const start = parseFloat(document.getElementById('start-' + id).value);
  const end = parseFloat(document.getElementById('end-' + id).value);
  const hook = document.getElementById('hook-' + id).value;
  const row = addJob('clip ' + id);
  const res = await fetch('/recut', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({clip_id: id, start, end, hook})
  });
  const {job_id} = await res.json();
  pollJob(job_id, row, 'clip ' + id + ' re-render');
}
async function decide(id, decision) {
  const tags = [...document.querySelectorAll('.tags[data-clip="'+id+'"] .tag.on')].map(t => t.textContent);
  const res = await fetch('/decide', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({clip_id: id, decision, tags})
  });
  if (res.ok) document.getElementById('card-' + id).classList.add('done');
}
</script>
</body>
</html>
"""


def main() -> None:
    db.init_db()
    # UH_PORT lets the Mac launcher avoid port 5000 (taken by AirPlay Receiver).
    port = int(os.environ.get("UH_PORT", "5000"))
    print(f"Uncommon Hours review dashboard -> http://localhost:{port}")
    app.run(host="127.0.0.1", port=port, debug=False)


if __name__ == "__main__":
    main()

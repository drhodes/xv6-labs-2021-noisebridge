#!/usr/bin/env python3
"""Noisebridge 6.S081 / 6.1810 Handin & Autograder server.

Zero external dependencies (Python 3 stdlib only).
- Issues unique per-student API keys mapped to Open edX usernames via POST /api/keys/issue
  (authenticated with X-Admin-Secret: $NBX_HANDIN_SECRET).
- Runs authoritative MIT grade-lab-* + gradelib.py scripts from /opt/graders/<lab>/.
- Syncs parsed Score: X/Y back to Open edX LMS via POST $LMS_GRADE_WEBHOOK.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("HANDIN_PORT", "8090"))
DB_PATH = Path(os.environ.get("HANDIN_DB", "/data/handin.sqlite3"))
GRADERS_DIR = Path(os.environ.get("GRADERS_DIR", "/opt/graders"))
GRADE_TIMEOUT = int(os.environ.get("GRADE_TIMEOUT", "120"))
HANDIN_SECRET = os.environ.get("NBX_HANDIN_SECRET", "").strip()
LMS_GRADE_WEBHOOK = os.environ.get("LMS_GRADE_WEBHOOK", "http://lms:8000/nbx-handin/grade").strip()
LMS_HOST_HEADER = os.environ.get("LMS_HOST_HEADER", "nbx.proofbased.org").strip()
DEFAULT_COURSE_ID = os.environ.get("NBX_COURSE_ID", "course-v1:NBx+NB6.1810+2026-07").strip()
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MiB
LABS = ("util", "syscall", "pgtbl", "traps", "cow", "thread", "net", "lock", "fs", "mmap")
SCORE_RE = re.compile(r"Score:\s*(\d+)\s*/\s*(\d+)")

DB_LOCK = threading.Lock()


def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with DB_LOCK, db_connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS api_keys (
                key TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                email TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner TEXT NOT NULL,
                lab TEXT NOT NULL,
                status TEXT NOT NULL,
                score INTEGER,
                max_score INTEGER,
                duration_s REAL,
                grade_synced INTEGER NOT NULL DEFAULT 0,
                log TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            """
        )
        # Lightweight migrations for existing DBs
        for sql in (
            "ALTER TABLE api_keys ADD COLUMN email TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE submissions ADD COLUMN grade_synced INTEGER NOT NULL DEFAULT 0",
        ):
            try:
                conn.execute(sql)
            except sqlite3.OperationalError:
                pass

        admin_key = os.environ.get("NBX_ADMIN_KEY", "").strip()
        if admin_key:
            conn.execute(
                "INSERT OR IGNORE INTO api_keys (key, owner, email, created_at) VALUES (?, ?, ?, ?)",
                (admin_key, "noisebridge-admin", "", int(time.time())),
            )
        elif conn.execute("SELECT COUNT(*) FROM api_keys").fetchone()[0] == 0:
            gen = "nbx_" + secrets.token_hex(16)
            conn.execute(
                "INSERT INTO api_keys (key, owner, email, created_at) VALUES (?, ?, ?, ?)",
                (gen, "noisebridge-cohort", "", int(time.time())),
            )
            print(f"[handin] Generated initial cohort API key: {gen}", flush=True)


def check_admin_secret(provided: str) -> bool:
    if not HANDIN_SECRET or not provided:
        return False
    return hmac.compare_digest(HANDIN_SECRET, provided)


def issue_student_key(username: str, email: str = "") -> tuple[str, bool]:
    """Return (api_key, created) for the given Open edX username."""
    with DB_LOCK, db_connect() as conn:
        row = conn.execute(
            "SELECT key FROM api_keys WHERE owner = ? ORDER BY created_at ASC LIMIT 1",
            (username,),
        ).fetchone()
        if row:
            if email:
                conn.execute("UPDATE api_keys SET email = ? WHERE key = ?", (email, row["key"]))
            return row["key"], False
        new_key = "nbx_" + secrets.token_hex(16)
        conn.execute(
            "INSERT INTO api_keys (key, owner, email, created_at) VALUES (?, ?, ?, ?)",
            (new_key, username, email, int(time.time())),
        )
        return new_key, True


def lookup_owner(api_key: str) -> str | None:
    if not api_key:
        return None
    with DB_LOCK, db_connect() as conn:
        rows = conn.execute("SELECT key, owner FROM api_keys").fetchall()
    for row in rows:
        if hmac.compare_digest(row["key"], api_key):
            return row["owner"]
    return None


def safe_extract_tar(tar_path: Path, dest: Path) -> None:
    dest_resolved = dest.resolve()
    with tarfile.open(tar_path, "r:*") as tf:
        for member in tf.getmembers():
            if member.islnk() or member.issym() or member.isdev():
                continue
            target = (dest / member.name).resolve()
            if not str(target).startswith(str(dest_resolved) + os.sep) and target != dest_resolved:
                raise ValueError(f"Unsafe tar entry: {member.name}")
            tf.extract(member, dest)


def find_lab_root(extract_dir: Path) -> Path:
    if (extract_dir / "Makefile").is_file():
        return extract_dir
    for child in extract_dir.iterdir():
        if child.is_dir() and (child / "Makefile").is_file():
            return child
    return extract_dir


def run_grader(tar_bytes: bytes, lab: str) -> tuple[str, int | None, int | None, float, str]:
    grader_src = GRADERS_DIR / lab
    if not grader_src.is_dir():
        return "error", None, None, 0.0, f"No authoritative grader found for lab '{lab}'"

    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"nbx-{lab}-") as td:
        tmp = Path(td)
        tar_path = tmp / "submission.tar.gz"
        tar_path.write_bytes(tar_bytes)
        work = tmp / "work"
        work.mkdir()
        try:
            safe_extract_tar(tar_path, work)
        except Exception as exc:
            return "error", None, None, time.monotonic() - start, f"Invalid archive: {exc}"

        lab_root = find_lab_root(work)
        if not (lab_root / "Makefile").is_file():
            return "error", None, None, time.monotonic() - start, "Archive missing Makefile at root."

        # Overlay authoritative MIT grader scripts so students cannot tamper with tests
        for gf in grader_src.iterdir():
            if gf.is_file():
                dst = lab_root / gf.name
                shutil.copy2(gf, dst)
                if gf.name.startswith("grade-lab-"):
                    dst.chmod(0o755)

        try:
            proc = subprocess.run(
                ["make", "grade"],
                cwd=str(lab_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=GRADE_TIMEOUT,
                check=False,
            )
            log = proc.stdout or ""
            m = SCORE_RE.findall(log)
            if m:
                score, max_score = int(m[-1][0]), int(m[-1][1])
                status = "passed" if score == max_score else "graded"
            else:
                score, max_score = None, None
                status = "failed" if proc.returncode != 0 else "graded"
            return status, score, max_score, round(time.monotonic() - start, 2), log
        except subprocess.TimeoutExpired as exc:
            out = (exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))
            return "timeout", None, None, round(time.monotonic() - start, 2), out + f"\n[handin] Timed out after {GRADE_TIMEOUT}s\n"


def sync_grade_to_lms(username: str, lab: str, score: int, max_score: int, sub_id: int) -> dict:
    if not HANDIN_SECRET or not LMS_GRADE_WEBHOOK:
        return {"ok": False, "reason": "webhook not configured"}
    payload = json.dumps({
        "username": username,
        "course_id": DEFAULT_COURSE_ID,
        "lab": lab,
        "score": score,
        "max_score": max_score,
        "submission_id": sub_id,
    }).encode("utf-8")
    req = urllib.request.Request(
        LMS_GRADE_WEBHOOK,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Handin-Secret": HANDIN_SECRET,
            "Host": LMS_HOST_HEADER,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"[handin] grade sync HTTP {exc.code}: {body}", flush=True)
        return {"ok": False, "status": exc.code, "error": body[:300]}
    except Exception as exc:
        print(f"[handin] grade sync error: {exc}", flush=True)
        return {"ok": False, "error": str(exc)}


INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>NBx 6.S081 / 6.1810 Handin &amp; Autograder</title>
<style>
  body { background:#0d1117; color:#e6edf3; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; max-width:960px; margin:0 auto; padding:28px 20px; line-height:1.5; }
  h1 { color:#58a6ff; margin-top:0; }
  .card { background:#161b22; border:1px solid #30363d; border-radius:10px; padding:20px; margin-bottom:20px; }
  label { display:block; font-size:13px; color:#8b949e; margin:10px 0 4px; }
  input, select { background:#0d1117; color:#e6edf3; border:1px solid #30363d; border-radius:6px; padding:8px 10px; font-family:ui-monospace,monospace; width:100%; box-sizing:border-box; }
  button { margin-top:14px; background:#238636; color:#fff; border:1px solid #2ea043; border-radius:6px; padding:9px 18px; font-weight:600; cursor:pointer; }
  button:hover { background:#2ea043; }
  pre { background:#0d1117; border:1px solid #30363d; border-radius:6px; padding:12px; overflow:auto; max-height:420px; font-size:12.5px; }
  code { color:#79c0ff; font-family:ui-monospace,monospace; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { padding:8px 10px; border-bottom:1px solid #21262d; text-align:left; }
  th { color:#8b949e; }
  .pill { padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; }
  .passed { background:rgba(35,134,54,.25); color:#3fb950; }
  .graded { background:rgba(210,153,34,.2); color:#d29922; }
  .error, .failed, .timeout { background:rgba(248,81,73,.2); color:#f85149; }
</style>
</head>
<body>
  <h1>NBx 6.S081 / 6.1810 Handin &amp; Autograder</h1>
  <p>Authoritative MIT <code>make grade</code> runner with per-student Open edX API keys and automatic Progress score sync.</p>

  <div class="card">
    <h3 style="margin-top:0;">Submit Lab Tarball</h3>
    <label for="key">Your Personal API Key (find it on the Lab 1 page inside Open edX)</label>
    <input id="key" type="password" placeholder="nbx_..."/>
    <label for="lab">Lab</label>
    <select id="lab">
      <option value="util">util (Lab 1)</option>
      <option value="syscall">syscall (Lab 2)</option>
      <option value="pgtbl">pgtbl (Lab 3)</option>
      <option value="traps">traps (Lab 4)</option>
      <option value="cow">cow (Lab 5)</option>
      <option value="thread">thread (Lab 6)</option>
      <option value="net">net (Lab 7)</option>
      <option value="lock">lock (Lab 8)</option>
      <option value="fs">fs (Lab 9)</option>
      <option value="mmap">mmap (Lab 10)</option>
    </select>
    <label for="file">Lab archive (<code>.tar.gz</code> from <code>git archive</code> or <code>make tarball</code>)</label>
    <input id="file" type="file" accept=".tar.gz,.tgz,.tar"/>
    <button id="submit">Upload &amp; Run make grade</button>
    <pre id="out" style="display:none; margin-top:14px;"></pre>
  </div>

  <div class="card">
    <h3 style="margin-top:0;">CLI Equivalent (<code>make handin</code>)</h3>
    <pre>git archive --format=tar.gz --output=/tmp/lab.tar.gz HEAD
curl -X POST "https://nbx.proofbased.org/nbx-handin/api/handin?lab=util" \\
  -H "X-API-Key: $(cat myapi.key)" \\
  --data-binary @/tmp/lab.tar.gz</pre>
  </div>

  <div class="card">
    <h3 style="margin-top:0;">Recent Submissions</h3>
    <table>
      <thead><tr><th>ID</th><th>Student</th><th>Lab</th><th>Score</th><th>Synced</th><th>Status</th><th>Time</th></tr></thead>
      <tbody id="rows"></tbody>
    </table>
  </div>

<script>
const apiBase = location.pathname.replace(/\/$/, '') + '/api';
async function refresh() {
  const res = await fetch(apiBase + '/submissions');
  const data = await res.json();
  document.getElementById('rows').innerHTML = data.submissions.map(s =>
    `<tr><td>#${s.id}</td><td>${s.owner}</td><td><code>${s.lab}</code></td>` +
    `<td>${s.score === null ? '-' : s.score + '/' + s.max_score}</td>` +
    `<td>${s.grade_synced ? '✓' : '–'}</td>` +
    `<td><span class="pill ${s.status}">${s.status}</span></td><td>${s.duration_s}s</td></tr>`
  ).join('');
}
document.getElementById('submit').addEventListener('click', async () => {
  const key = document.getElementById('key').value.trim();
  const lab = document.getElementById('lab').value;
  const f = document.getElementById('file').files[0];
  const out = document.getElementById('out');
  if (!key || !f) { out.style.display='block'; out.textContent='Provide both API key and .tar.gz file.'; return; }
  out.style.display='block'; out.textContent='Running make grade in sandbox...';
  const buf = await f.arrayBuffer();
  const res = await fetch(`${apiBase}/handin?lab=${encodeURIComponent(lab)}`, {
    method: 'POST', headers: { 'X-API-Key': key }, body: buf
  });
  const data = await res.json();
  const syncMsg = data.grade_sync ? (data.grade_sync.ok ? 'synced to Open edX!' : 'sync failed: ' + JSON.stringify(data.grade_sync)) : '-';
  out.textContent = `Student: ${data.owner ?? '-'} | Status: ${data.status} | Score: ${data.score ?? '-'}/${data.max_score ?? '-'} (${data.duration_s ?? 0}s) | Progress: ${syncMsg}\n\n${data.log || data.error || ''}`;
  refresh();
});
refresh();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _strip_prefix(self, path: str) -> str:
        if path.startswith("/nbx-handin"):
            path = path[len("/nbx-handin"):] or "/"
        return path

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = self._strip_prefix(parsed.path)
        if path == "/health":
            self._send_json(HTTPStatus.OK, {"ok": True, "labs": list(LABS), "webhook_configured": bool(HANDIN_SECRET)})
            return
        if path == "/api/submissions":
            with DB_LOCK, db_connect() as conn:
                rows = conn.execute(
                    "SELECT id, owner, lab, status, score, max_score, duration_s, grade_synced, created_at "
                    "FROM submissions ORDER BY id DESC LIMIT 50"
                ).fetchall()
            self._send_json(HTTPStatus.OK, {"submissions": [dict(r) for r in rows]})
            return
        if path == "/":
            raw = INDEX_HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = self._strip_prefix(parsed.path)

        if path == "/api/keys/issue":
            if not check_admin_secret(self.headers.get("X-Admin-Secret", "").strip()):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid X-Admin-Secret."})
                return
            length = int(self.headers.get("Content-Length", "0"))
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body."})
                return
            username = str(body.get("username", "")).strip()
            email = str(body.get("email", "")).strip()
            if not username:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "username is required."})
                return
            key, created = issue_student_key(username, email)
            self._send_json(HTTPStatus.OK, {"username": username, "api_key": key, "created": created})
            return

        if path != "/api/handin":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        qs = parse_qs(parsed.query)
        lab = (qs.get("lab", [""])[0] or "").strip().lower()
        if lab not in LABS:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid lab '{lab}'. Must be one of {LABS}."})
            return
        api_key = (self.headers.get("X-API-Key") or qs.get("key", [""])[0] or "").strip()
        owner = lookup_owner(api_key)
        if not owner:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid or missing X-API-Key."})
            return
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_UPLOAD_BYTES:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Upload must be 1..{MAX_UPLOAD_BYTES} bytes."})
            return
        body = self.rfile.read(length)
        status, score, max_score, duration_s, log = run_grader(body, lab)
        with DB_LOCK, db_connect() as conn:
            cur = conn.execute(
                "INSERT INTO submissions (owner, lab, status, score, max_score, duration_s, grade_synced, log, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (owner, lab, status, score, max_score, duration_s, log, int(time.time())),
            )
            sub_id = cur.lastrowid

        grade_sync = None
        if score is not None and max_score is not None:
            grade_sync = sync_grade_to_lms(owner, lab, score, max_score, sub_id)
            if grade_sync.get("ok"):
                with DB_LOCK, db_connect() as conn:
                    conn.execute("UPDATE submissions SET grade_synced = 1 WHERE id = ?", (sub_id,))

        self._send_json(
            HTTPStatus.OK,
            {
                "id": sub_id,
                "owner": owner,
                "lab": lab,
                "status": status,
                "score": score,
                "max_score": max_score,
                "duration_s": duration_s,
                "grade_sync": grade_sync,
                "log": log,
            },
        )

    def log_message(self, fmt: str, *args) -> None:
        print(f"[handin] {self.address_string()} - {fmt % args}", flush=True)


def main() -> None:
    init_db()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"[handin] Listening on :{PORT} (graders={GRADERS_DIR}, db={DB_PATH}, webhook={LMS_GRADE_WEBHOOK})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

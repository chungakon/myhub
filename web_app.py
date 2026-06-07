#!/usr/bin/env python3
"""
web_app.py — 视频转文案的网页端

启动: python3 web_app.py
打开: http://localhost:5321

功能 (把 5 个 feature 全部接进网页):
  - 上传一个或多个视频/音频
  - 自动语言检测 (可选指定)
  - 分段时间戳 + SRT 字幕
  - AI 整理 (去口水话 + 摘要 + 关键点)
  - 下载结果文件
"""
import os
import sys
import json
import time
import uuid
import threading
from pathlib import Path

from flask import Flask, request, jsonify, render_template_string, send_from_directory, abort

sys.path.insert(0, str(Path(__file__).parent))
from core import process_video  # noqa: E402

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024  # 500MB

UPLOAD_DIR = Path("/tmp/v2t_uploads")
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
RESULT_DIR = Path("/tmp/v2t_results")
RESULT_DIR.mkdir(parents=True, exist_ok=True)

# 内存里的 job 状态 (重启会丢, vibecoding 接受)
jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()


# ---------------------------------------------------------------------------
# 后台 worker
# ---------------------------------------------------------------------------
def _run_job(job_id: str, files: list[str], options: dict) -> None:
    """每个文件单独跑 process_video, 汇总到 job 上"""
    results = []
    total = len(files)
    for idx, video in enumerate(files, 1):
        with jobs_lock:
            jobs[job_id]["progress"] = f"处理 {idx}/{total}: {Path(video).name}"
            jobs[job_id]["done"] = idx - 1
        try:
            r = process_video(
                video,
                language=options.get("lang", "auto"),
                with_timestamps=options.get("timestamps", False),
                with_clean=options.get("clean", False),
                keep_audio=False,
                progress_cb=lambda m, jid=job_id: _append_log(jid, m),
            )
            # 把生成的产物复制到 result_dir
            base = Path(video).stem
            out_files = []
            for key in ("text_path", "srt_path", "cleaned_path"):
                p = r.get(key)
                if p and os.path.isfile(p):
                    dst = RESULT_DIR / f"{job_id}_{base}_{Path(p).name}"
                    import shutil
                    shutil.copy(p, dst)
                    out_files.append({
                        "kind": Path(p).suffix.lstrip("."),
                        "name": Path(p).name,
                        "url": f"/download/{dst.name}",
                        "size": dst.stat().st_size,
                    })
            text = Path(r["text_path"]).read_text(encoding="utf-8") if r.get("text_path") else ""
            cleaned = ""
            if r.get("cleaned_path"):
                cleaned = Path(r["cleaned_path"]).read_text(encoding="utf-8")
            results.append({
                "video": Path(video).name,
                "language": r.get("language"),
                "text": text,
                "cleaned": cleaned,
                "files": out_files,
            })
        except Exception as e:
            _append_log(job_id, f"[fail] {Path(video).name}: {e}")
            results.append({"video": Path(video).name, "error": str(e), "files": []})
        # 删上传文件
        try:
            os.remove(video)
        except OSError:
            pass

    with jobs_lock:
        jobs[job_id]["status"] = "done"
        jobs[job_id]["progress"] = f"完成 {total}/{total}"
        jobs[job_id]["done"] = total
        jobs[job_id]["results"] = results


def _append_log(job_id: str, msg: str) -> None:
    with jobs_lock:
        if "logs" not in jobs[job_id]:
            jobs[job_id]["logs"] = []
        jobs[job_id]["logs"].append(msg)
        if len(jobs[job_id]["logs"]) > 200:
            jobs[job_id]["logs"] = jobs[job_id]["logs"][-200:]


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/api/transcribe", methods=["POST"])
def api_transcribe():
    if "videos" not in request.files and "video" not in request.files:
        return jsonify({"error": "no file uploaded"}), 400

    files = request.files.getlist("videos")
    if not files:
        files = [request.files["video"]]

    options = {
        "lang": request.form.get("lang", "auto"),
        "timestamps": request.form.get("timestamps") == "on",
        "clean": request.form.get("clean") == "on",
    }

    job_id = uuid.uuid4().hex[:8]
    saved_paths = []
    for f in files:
        if not f.filename:
            continue
        suffix = Path(f.filename).suffix
        save_path = UPLOAD_DIR / f"{job_id}_{uuid.uuid4().hex[:6]}{suffix}"
        f.save(save_path)
        saved_paths.append(str(save_path))

    if not saved_paths:
        return jsonify({"error": "empty upload"}), 400

    with jobs_lock:
        jobs[job_id] = {
            "status": "running",
            "total": len(saved_paths),
            "done": 0,
            "progress": "排队中...",
            "options": options,
            "files": [Path(p).name for p in saved_paths],
            "logs": [],
            "results": [],
        }

    threading.Thread(target=_run_job, args=(job_id, saved_paths, options), daemon=True).start()
    return jsonify({"job_id": job_id, "total": len(saved_paths)})


@app.route("/api/jobs/<job_id>")
def api_job(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            abort(404)
        # 不返回 logs 太长
        return jsonify({
            "status": job["status"],
            "total": job["total"],
            "done": job["done"],
            "progress": job["progress"],
            "options": job["options"],
            "files": job["files"],
            "logs": job.get("logs", [])[-30:],
            "results": job.get("results", []),
        })


@app.route("/download/<path:filename>")
def download(filename):
    return send_from_directory(RESULT_DIR, filename, as_attachment=True)


# ---------------------------------------------------------------------------
# HTML (单页应用, 内联)
# ---------------------------------------------------------------------------
HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>video2text — 视频转文案</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", sans-serif;
    background: linear-gradient(135deg, #f6f8fb 0%, #e9eef5 100%);
    min-height: 100vh; color: #1a202c; padding: 20px;
  }
  .container { max-width: 920px; margin: 0 auto; }
  h1 { font-size: 28px; margin-bottom: 6px; }
  .subtitle { color: #718096; margin-bottom: 24px; font-size: 14px; }
  .card {
    background: white; border-radius: 12px; padding: 24px;
    box-shadow: 0 1px 3px rgba(0,0,0,0.06), 0 1px 2px rgba(0,0,0,0.04);
    margin-bottom: 16px;
  }
  .drop-zone {
    border: 2px dashed #cbd5e0; border-radius: 10px; padding: 40px 20px;
    text-align: center; transition: all 0.2s; cursor: pointer;
    background: #fafbfc;
  }
  .drop-zone.drag { border-color: #4299e1; background: #ebf8ff; }
  .drop-zone:hover { border-color: #4299e1; }
  .drop-zone .icon { font-size: 36px; margin-bottom: 8px; }
  .drop-zone .hint { color: #718096; font-size: 13px; margin-top: 6px; }
  .opts { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; margin: 16px 0; }
  .opt label { display: block; font-size: 13px; color: #4a5568; margin-bottom: 4px; }
  select, input[type=checkbox]+span { font-size: 14px; }
  select {
    width: 100%; padding: 8px 10px; border: 1px solid #cbd5e0; border-radius: 6px;
    background: white;
  }
  .check { display: flex; align-items: center; gap: 6px; padding: 8px 0; font-size: 14px; }
  button {
    background: #4299e1; color: white; border: 0; padding: 11px 24px;
    border-radius: 6px; font-size: 14px; font-weight: 500; cursor: pointer;
    transition: background 0.15s;
  }
  button:hover:not(:disabled) { background: #3182ce; }
  button:disabled { background: #a0aec0; cursor: not-allowed; }
  button.ghost { background: white; color: #4a5568; border: 1px solid #cbd5e0; }
  button.ghost:hover:not(:disabled) { background: #f7fafc; }
  .file-list { list-style: none; padding: 0; margin: 12px 0; }
  .file-list li {
    padding: 8px 12px; background: #edf2f7; border-radius: 6px; margin-bottom: 4px;
    font-size: 13px; color: #2d3748; display: flex; justify-content: space-between;
  }
  .progress-bar {
    height: 6px; background: #e2e8f0; border-radius: 3px; overflow: hidden;
    margin: 12px 0;
  }
  .progress-bar .fill {
    height: 100%; background: #4299e1; transition: width 0.3s; width: 0%;
  }
  .logs {
    font-family: "SF Mono", Menlo, monospace; font-size: 12px; color: #2d3748;
    background: #1a202c; color: #e2e8f0; padding: 12px; border-radius: 6px;
    max-height: 160px; overflow-y: auto; white-space: pre-wrap;
  }
  .result { border-left: 3px solid #4299e1; padding: 12px 16px; margin: 12px 0; background: #f7fafc; border-radius: 0 6px 6px 0; }
  .result h3 { font-size: 15px; margin-bottom: 6px; color: #2b6cb0; }
  .result .meta { font-size: 12px; color: #718096; margin-bottom: 8px; }
  .result pre {
    white-space: pre-wrap; word-wrap: break-word; font-family: inherit;
    font-size: 14px; line-height: 1.6; color: #2d3748;
    max-height: 300px; overflow-y: auto;
  }
  .result .files { margin-top: 10px; display: flex; gap: 8px; flex-wrap: wrap; }
  .result .files a {
    display: inline-block; padding: 6px 12px; background: white;
    border: 1px solid #cbd5e0; border-radius: 4px; text-decoration: none;
    color: #4a5568; font-size: 12px;
  }
  .result .files a:hover { background: #edf2f7; }
  .hidden { display: none; }
  .err { color: #c53030; }
  .row { display: flex; gap: 8px; align-items: center; }
</style>
</head>
<body>
<div class="container">
  <h1>video2text</h1>
  <p class="subtitle">把视频/音频转成文字 · 支持批量、时间戳、AI 整理</p>

  <div class="card" id="uploadCard">
    <div class="drop-zone" id="dropZone">
      <div class="icon">📂</div>
      <div><b>拖视频到这里</b> 或点击选择</div>
      <div class="hint">支持 mp4 / mov / mkv / webm / mp3 / wav / m4a</div>
      <input type="file" id="fileInput" multiple accept="video/*,audio/*" class="hidden">
    </div>

    <ul class="file-list hidden" id="fileList"></ul>

    <div class="opts">
      <div>
        <label>语言</label>
        <select id="lang">
          <option value="auto" selected>自动检测</option>
          <option value="zh">中文</option>
          <option value="en">English</option>
          <option value="ja">日本語</option>
          <option value="ko">한국어</option>
          <option value="fr">Français</option>
        </select>
      </div>
      <div class="check">
        <input type="checkbox" id="ts"><span>输出 SRT 字幕（带时间戳）</span>
      </div>
      <div class="check">
        <input type="checkbox" id="clean" checked><span>AI 整理（去口水话+摘要）</span>
      </div>
    </div>

    <div class="row">
      <button id="submit" disabled>开始处理</button>
      <button class="ghost" id="clearBtn">清空</button>
      <span id="statusText" style="color:#718096;font-size:13px;margin-left:auto"></span>
    </div>

    <div class="progress-bar hidden" id="progressBar">
      <div class="fill" id="progressFill"></div>
    </div>
    <div class="logs hidden" id="logs"></div>
  </div>

  <div id="results"></div>
</div>

<script>
  const dropZone = document.getElementById('dropZone');
  const fileInput = document.getElementById('fileInput');
  const fileList = document.getElementById('fileList');
  const submitBtn = document.getElementById('submit');
  const clearBtn = document.getElementById('clearBtn');
  const statusText = document.getElementById('statusText');
  const progressBar = document.getElementById('progressBar');
  const progressFill = document.getElementById('progressFill');
  const logsEl = document.getElementById('logs');
  const resultsEl = document.getElementById('results');
  const langEl = document.getElementById('lang');
  const tsEl = document.getElementById('ts');
  const cleanEl = document.getElementById('clean');

  let pendingFiles = [];
  let pollTimer = null;

  dropZone.addEventListener('click', () => fileInput.click());
  dropZone.addEventListener('dragover', e => { e.preventDefault(); dropZone.classList.add('drag'); });
  dropZone.addEventListener('dragleave', () => dropZone.classList.remove('drag'));
  dropZone.addEventListener('drop', e => {
    e.preventDefault(); dropZone.classList.remove('drag');
    addFiles([...e.dataTransfer.files]);
  });
  fileInput.addEventListener('change', e => addFiles([...e.target.files]));

  function addFiles(files) {
    for (const f of files) {
      if (!pendingFiles.find(x => x.name === f.name && x.size === f.size)) {
        pendingFiles.push(f);
      }
    }
    renderFileList();
  }

  function renderFileList() {
    if (pendingFiles.length === 0) {
      fileList.classList.add('hidden');
      submitBtn.disabled = true;
      return;
    }
    fileList.classList.remove('hidden');
    fileList.innerHTML = pendingFiles.map((f, i) =>
      `<li><span>${escapeHtml(f.name)} (${(f.size/1024/1024).toFixed(1)} MB)</span><a href="#" data-i="${i}" class="rm">✕</a></li>`
    ).join('');
    fileList.querySelectorAll('.rm').forEach(a => a.onclick = e => {
      e.preventDefault();
      pendingFiles.splice(+a.dataset.i, 1);
      renderFileList();
    });
    submitBtn.disabled = false;
  }

  clearBtn.onclick = () => { pendingFiles = []; renderFileList(); resultsEl.innerHTML = ''; statusText.textContent = ''; };

  submitBtn.onclick = async () => {
    if (pendingFiles.length === 0) return;
    submitBtn.disabled = true;
    submitBtn.textContent = '上传中...';
    progressBar.classList.remove('hidden');
    progressFill.style.width = '0%';
    logsEl.classList.remove('hidden');
    logsEl.textContent = '';

    const fd = new FormData();
    for (const f of pendingFiles) fd.append('videos', f);
    fd.append('lang', langEl.value);
    if (tsEl.checked) fd.append('timestamps', 'on');
    if (cleanEl.checked) fd.append('clean', 'on');

    try {
      const r = await fetch('/api/transcribe', { method: 'POST', body: fd });
      const j = await r.json();
      if (j.error) { statusText.textContent = '错误: ' + j.error; submitBtn.disabled = false; return; }
      statusText.textContent = `任务 ${j.job_id} · 共 ${j.total} 个文件`;
      submitBtn.textContent = '处理中...';
      pollJob(j.job_id);
    } catch (e) {
      statusText.textContent = '上传失败: ' + e.message;
      submitBtn.disabled = false;
    }
  };

  function pollJob(jobId) {
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      try {
        const r = await fetch('/api/jobs/' + jobId);
        if (!r.ok) { setTimeout(() => pollJob(jobId), 2000); return; }
        const j = await r.json();
        const pct = j.total ? Math.round(j.done / j.total * 100) : 0;
        progressFill.style.width = pct + '%';
        statusText.textContent = `[${j.done}/${j.total}] ${j.progress}`;
        logsEl.textContent = (j.logs || []).join('\n');
        logsEl.scrollTop = logsEl.scrollHeight;
        if (j.status === 'done') {
          submitBtn.disabled = false;
          submitBtn.textContent = '开始处理';
          renderResults(j.results);
        } else {
          pollJob(jobId);
        }
      } catch (e) {
        setTimeout(() => pollJob(jobId), 2000);
      }
    }, 1200);
  }

  function renderResults(results) {
    resultsEl.innerHTML = results.map(r => {
      if (r.error) return `<div class="card"><div class="err">❌ ${escapeHtml(r.video)}: ${escapeHtml(r.error)}</div></div>`;
      const cleanedBlock = r.cleaned ? `<h3>🤖 AI 整理</h3><pre>${escapeHtml(r.cleaned)}</pre>` : '';
      return `
        <div class="card result">
          <h3>🎬 ${escapeHtml(r.video)}</h3>
          <div class="meta">语言: ${escapeHtml(r.language || '?')}</div>
          <h3>📝 原始 ASR</h3>
          <pre>${escapeHtml(r.text)}</pre>
          ${cleanedBlock}
          <div class="files">
            ${r.files.map(f => `<a href="${f.url}" download>⬇ ${escapeHtml(f.name)} (${(f.size/1024).toFixed(1)}KB)</a>`).join('')}
          </div>
        </div>`;
    }).join('');
  }

  function escapeHtml(s) {
    return (s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
  }
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# 启动
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5321)
    args = ap.parse_args()
    print(f"\n  video2text web  →  http://{args.host}:{args.port}\n")
    app.run(host=args.host, port=args.port, debug=False, threaded=True)

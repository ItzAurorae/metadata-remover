import os
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from io import BytesIO

from flask import Flask, request, jsonify, send_file, render_template_string
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB maximum

MAT2_BIN = os.environ.get("MAT2_BIN", "mat2")
EXIFTOOL_BIN = os.environ.get("EXIFTOOL_BIN", "exiftool")
PROCESS_TIMEOUT = 90

# Shared page styling and navigation for both tools.
COMMON_STYLE = r"""
*{box-sizing:border-box}
body{margin:0;background:#0c1018;color:#eef2ff;font:16px system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:900px;margin:7vh auto;padding:24px}
.panel{background:#151d2b;border:1px solid #273348;border-radius:22px;padding:32px;box-shadow:0 18px 60px #0004}
h1{font-size:clamp(28px,5vw,42px);margin:0 0 8px}
h2{margin-top:26px}
p{color:#b7c2d8;line-height:1.6}
nav{display:flex;gap:14px;flex-wrap:wrap;margin-bottom:24px}
nav a{color:#a9bcff;text-decoration:none}
nav a:hover{text-decoration:underline}
.drop{border:2px dashed #52627d;border-radius:16px;padding:34px 18px;text-align:center;margin:24px 0;transition:.15s}
.drop.hover{border-color:#8aa9ff;background:#1c2940}
.drop strong{display:block;font-size:19px;margin-bottom:8px}
button{border:0;border-radius:11px;padding:13px 20px;background:#6c8cff;color:#08101f;font-weight:700;cursor:pointer}
button.secondary{background:#26344b;color:#e8eeff}
button:disabled{opacity:.5;cursor:wait}
.file{color:#e4eaff;margin:12px 0;word-break:break-word}
.status{padding:14px;border-radius:12px;margin-top:16px;display:none;white-space:pre-wrap;overflow-wrap:anywhere}
.status.ok{display:block;background:#12372b;color:#b6f5d6}
.status.err{display:block;background:#40202a;color:#ffd0d9}
small{color:#94a3bb}
.foot{font-size:13px;margin-top:20px}
.actions{display:flex;gap:10px;flex-wrap:wrap;margin:12px 0}
pre{white-space:pre-wrap;word-break:break-word;background:#0b111b;border:1px solid #273348;border-radius:12px;padding:16px;overflow:auto;max-height:650px}
.result{margin-top:22px;display:none}
a{color:#a9bcff}
"""

NAV = r"""
<nav>
<a href="/">Metadata Remover</a>
<a href="/metadata-viewer">Metadata Viewer</a>
</nav>
"""

REMOVER_PAGE = r"""
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Metadata Remover</title>
<style>{{ style }}</style>
</head>
<body>
<main><div class="panel">
{{ nav|safe }}
<h1>Metadata Remover</h1>
<p>Upload a file to remove metadata when its format is supported. All file extensions are accepted; the processing engine determines whether it can clean the file.</p>

<div class="drop" id="drop">
<strong>Drop a file here</strong>
<p>or select a file from your device</p>
<input id="file" type="file" style="display:none">
<button id="browse" type="button">Choose file</button>
<div class="file" id="filename"></div>
<small>Maximum upload size: 50 MB. Any file extension is accepted.</small>
</div>

<button id="clean" type="button" disabled>Remove metadata</button>
<div class="status" id="status"></div>
<p class="foot">Your original file is not changed. Uploaded files are processed in a temporary folder and removed after processing.</p>
</div></main>
<script>
const fileInput=document.getElementById('file');
const drop=document.getElementById('drop');
const browse=document.getElementById('browse');
const clean=document.getElementById('clean');
const filename=document.getElementById('filename');
const statusBox=document.getElementById('status');
let selected=null;

browse.onclick=()=>fileInput.click();
fileInput.onchange=()=>chooseFile(fileInput.files[0]);

function chooseFile(file){
 selected=file||null;
 filename.textContent=selected?`${selected.name} (${(selected.size/1024/1024).toFixed(2)} MB)`:'';
 clean.disabled=!selected;
 statusBox.className='status';
 statusBox.textContent='';
}

drop.addEventListener('dragover',event=>{
 event.preventDefault();
 drop.classList.add('hover');
});
drop.addEventListener('dragleave',()=>{
 drop.classList.remove('hover');
});
drop.addEventListener('drop',event=>{
 event.preventDefault();
 drop.classList.remove('hover');
 chooseFile(event.dataTransfer.files[0]);
});

clean.onclick=async()=>{
 if(!selected)return;
 clean.disabled=true;
 browse.disabled=true;
 statusBox.className='status';
 statusBox.textContent='Processing file…';

 const formData=new FormData();
 formData.append('file',selected);

 try{
  const response=await fetch('/clean',{method:'POST',body:formData});
  if(!response.ok){
   let message='The file could not be processed.';
   try{const body=await response.json();message=body.error||message;}catch{}
   throw new Error(message);
  }

  const blob=await response.blob();
  const downloadUrl=URL.createObjectURL(blob);
  const link=document.createElement('a');
  link.href=downloadUrl;
  link.download=response.headers.get('X-Cleaned-Filename')||selected.name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(downloadUrl);

  statusBox.className='status ok';
  statusBox.textContent='Metadata removal completed. Your cleaned file has been downloaded.';
 }catch(error){
  statusBox.className='status err';
  statusBox.textContent=error.message;
 }finally{
  clean.disabled=!selected;
  browse.disabled=false;
 }
};
</script>
</body>
</html>
"""

VIEWER_PAGE = r"""
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Metadata Viewer</title>
<style>{{ style }}</style>
</head>
<body>
<main><div class="panel">
{{ nav|safe }}
<h1>Metadata Viewer</h1>
<p>Inspect metadata found inside your file. All file extensions can be selected, and the viewer will attempt to read metadata from supported formats.</p>

<div class="drop" id="drop">
<strong>Drop a file here</strong>
<p>or select a file from your device</p>
<input id="file" type="file" style="display:none">
<button id="browse" type="button">Choose file</button>
<div class="file" id="filename"></div>
<small>Maximum upload size: 50 MB. All extensions are accepted.</small>
</div>

<button id="inspect" type="button" disabled>View metadata</button>
<div class="status" id="status"></div>

<section class="result" id="result">
<h2>Metadata report</h2>
<div class="actions">
<button id="copy" type="button">Copy JSON</button>
<button class="secondary" id="download" type="button">Download JSON report</button>
</div>
<div id="gps"></div>
<pre id="output"></pre>
</section>

<p class="foot">Files are processed temporarily and are not intentionally stored. Metadata may include location, names, dates, device details, or software information.</p>
</div></main>
<script>
const fileInput=document.getElementById('file');
const drop=document.getElementById('drop');
const browse=document.getElementById('browse');
const inspect=document.getElementById('inspect');
const filename=document.getElementById('filename');
const statusBox=document.getElementById('status');
const result=document.getElementById('result');
const output=document.getElementById('output');
const gpsBox=document.getElementById('gps');
let selected=null;
let metadataReport=null;

browse.onclick=()=>fileInput.click();
fileInput.onchange=()=>chooseFile(fileInput.files[0]);

function chooseFile(file){
 selected=file||null;
 filename.textContent=selected?`${selected.name} (${(selected.size/1024/1024).toFixed(2)} MB)`:'';
 inspect.disabled=!selected;
 statusBox.className='status';
 statusBox.textContent='';
 result.style.display='none';
 metadataReport=null;
}

drop.addEventListener('dragover',event=>{
 event.preventDefault();
 drop.classList.add('hover');
});
drop.addEventListener('dragleave',()=>{
 drop.classList.remove('hover');
});
drop.addEventListener('drop',event=>{
 event.preventDefault();
 drop.classList.remove('hover');
 chooseFile(event.dataTransfer.files[0]);
});

inspect.onclick=async()=>{
 if(!selected)return;
 inspect.disabled=true;
 browse.disabled=true;
 statusBox.className='status';
 statusBox.textContent='Reading metadata…';

 const formData=new FormData();
 formData.append('file',selected);

 try{
  const response=await fetch('/view-metadata',{method:'POST',body:formData});
  const data=await response.json();
  if(!response.ok)throw new Error(data.error||'Metadata could not be read.');

  metadataReport=data;
  output.textContent=JSON.stringify(data,null,2);
  result.style.display='block';
  gpsBox.replaceChildren();

  if(data.gps&&data.gps.latitude!==undefined&&data.gps.longitude!==undefined){
   const lat=data.gps.latitude,lon=data.gps.longitude;
   const link=document.createElement('a');
   link.href=`https://www.openstreetmap.org/?mlat=${encodeURIComponent(lat)}&mlon=${encodeURIComponent(lon)}#map=16/${encodeURIComponent(lat)}/${encodeURIComponent(lon)}`;
   link.target='_blank';
   link.rel='noopener noreferrer';
   link.textContent='View GPS coordinates on OpenStreetMap';
   gpsBox.append('GPS: '+lat+', '+lon+' — ',link);
  }

  statusBox.className='status ok';
  statusBox.textContent='Metadata extraction completed.';
 }catch(error){
  statusBox.className='status err';
  statusBox.textContent=error.message;
 }finally{
  inspect.disabled=!selected;
  browse.disabled=false;
 }
};

document.getElementById('copy').onclick=async()=>{
 if(!metadataReport)return;
 try{
  await navigator.clipboard.writeText(JSON.stringify(metadataReport,null,2));
  statusBox.className='status ok';
  statusBox.textContent='Metadata JSON copied to clipboard.';
 }catch{
  statusBox.className='status err';
  statusBox.textContent='Clipboard access was unavailable. You can download the JSON report instead.';
 }
};

document.getElementById('download').onclick=()=>{
 if(!metadataReport)return;
 const blob=new Blob([JSON.stringify(metadataReport,null,2)],{type:'application/json'});
 const url=URL.createObjectURL(blob);
 const link=document.createElement('a');
 link.href=url;
 link.download='metadata-report.json';
 link.click();
 URL.revokeObjectURL(url);
};
</script>
</body>
</html>
"""

def safe_original_filename(filename):
    """Return a safe filename for download headers."""
    cleaned = secure_filename(Path(filename or "uploaded-file").name)
    return cleaned or "uploaded-file"

def create_temp_upload(upload, folder_prefix, original_name):
    """Save the upload while preserving its sanitized filename and extension."""
    temp_dir = tempfile.mkdtemp(prefix=folder_prefix)

    safe_name = safe_original_filename(original_name)
    path = Path(temp_dir) / safe_name

    upload.save(path)

    return temp_dir, path

@app.get("/")
def home():
    return render_template_string(REMOVER_PAGE, style=COMMON_STYLE, nav=NAV)

@app.get("/metadata-viewer")
def metadata_viewer():
    return render_template_string(VIEWER_PAGE, style=COMMON_STYLE, nav=NAV)

@app.get("/health")
def health():
    return jsonify(status="ok")

@app.post("/clean")
def clean_file():
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return jsonify(error="Please choose a file first."), 400

    original_name = safe_original_filename(upload.filename)
    workdir, input_path = create_temp_upload(
    upload, "metadata-remover-", original_name
)

    try:
        # No extension whitelist. MAT2 decides whether this format is supported.
        try:
            process = subprocess.run(
                [MAT2_BIN, "--inplace", str(input_path)],
                capture_output=True,
                text=True,
                timeout=PROCESS_TIMEOUT,
            )
        except FileNotFoundError:
            return jsonify(error="The metadata-removal engine (MAT2) is unavailable."), 500
        except subprocess.TimeoutExpired:
            return jsonify(error="Processing timed out. Please try a smaller file."), 408

        if process.returncode != 0:
            detail = (process.stderr or process.stdout or "").strip()
            message = (
                "This format is unsupported by MAT2, or the file could not be processed. "
                "No cleaned file was produced."
            )
            if detail:
                message += " " + detail[:350]
            return jsonify(error=message), 422

        cleaned_data = input_path.read_bytes()
        return send_file(
            BytesIO(cleaned_data),
            as_attachment=True,
            download_name=original_name,
            mimetype="application/octet-stream",
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

@app.post("/view-metadata")
def view_metadata():
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return jsonify(error="Please choose a file first."), 400

    original_name = safe_original_filename(upload.filename)
    workdir, input_path = create_temp_upload(
    upload, "metadata-viewer-", original_name
)

    try:
        # ExifTool reads a wide variety of file types and returns structured JSON.
        try:
            process = subprocess.run(
                [EXIFTOOL_BIN, "-json", "-G1", "-a", "-s", str(input_path)],
                capture_output=True,
                text=True,
                timeout=PROCESS_TIMEOUT,
            )
        except FileNotFoundError:
            return jsonify(error="The metadata-reading engine (ExifTool) is unavailable."), 500
        except subprocess.TimeoutExpired:
            return jsonify(error="Metadata extraction timed out."), 408

        if not process.stdout.strip():
            return jsonify(error="No readable metadata was found, or this format is unsupported."), 422

        try:
            entries = json.loads(process.stdout)
        except json.JSONDecodeError:
            return jsonify(error="The metadata reader returned invalid JSON."), 422

        metadata = entries[0] if entries else {}
        if not isinstance(metadata, dict):
            return jsonify(error="The metadata reader returned an unexpected result."), 422

        # Strip local temporary paths and duplicate identifying file path fields.
        metadata = {
            key: value
            for key, value in metadata.items()
            if key not in {"SourceFile", "FileName", "Directory"}
        }

        if not metadata:
            return jsonify(error="No readable metadata was found in this file."), 422

        report = {
            "filename": original_name,
            "metadata": metadata,
        }

        # ExifTool may provide decimal GPS values or strings. Normalize if possible.
        latitude = metadata.get("GPSLatitude")
        longitude = metadata.get("GPSLongitude")
        if latitude is not None and longitude is not None:
            try:
                report["gps"] = {
                    "latitude": float(latitude),
                    "longitude": float(longitude),
                }
            except (TypeError, ValueError):
                pass

        return jsonify(report)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

@app.errorhandler(413)
def upload_too_large(_error):
    return jsonify(error="The file is too large. Maximum upload size is 50 MB."), 413

@app.errorhandler(400)
def bad_request(_error):
    return jsonify(error="The upload request was invalid. Please try again."), 400

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
    )

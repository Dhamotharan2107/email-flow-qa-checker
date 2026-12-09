#!/usr/bin/env python3
"""
app.py - Optional web page version.

Run:  python app.py
 then open http://127.0.0.1:5000 in your browser.

Upload a CSV product list and click Run to generate the same report
as the command-line version.
"""

from flask import Flask, Response, render_template_string, request
from pathlib import Path
import tempfile

from email_flow import HERE, describe_run, get_ai, load_products, render_html, run_pipeline

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024  # 1 MB upload limit

FORM = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Pinecrest email flow</title>
<style>
body{margin:0;background:#EDF1F0;color:#15221E;font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:640px;margin:0 auto;padding:40px 20px}
h1{margin:0 0 6px;color:#1F4A3D;font-size:28px} .lead{margin:0 0 24px;color:#586964}
form{background:#fff;border:1px solid #D2DBD8;border-radius:8px;padding:24px}
label{display:block;font-weight:700;margin:0 0 4px} .field{margin-bottom:18px}
.hint{display:block;font-weight:400;color:#586964;font-size:14px}
input[type=file],input[type=password]{width:100%;padding:8px;border:1px solid #D2DBD8;border-radius:6px;font:inherit}
.check{display:flex;gap:10px;align-items:flex-start;margin-bottom:12px} .check label{margin:0;font-weight:400}
button{background:#1F4A3D;color:#fff;border:0;border-radius:6px;padding:12px 24px;font:inherit;font-weight:700;cursor:pointer}
:focus-visible{outline:3px solid #2B6A87;outline-offset:2px}
.status{margin:0 0 20px;padding:10px 14px;border-radius:6px;background:#E0F1E8;color:#1E7A4C}
.status.off{background:#FAEFD0;color:#8F5B00}
.err{margin:0 0 20px;padding:10px 14px;border-radius:6px;background:#FBE3E0;color:#AE2A20}

/* Mobile: stack form fields on narrow screens */
@media(max-width:560px){
  main{padding:24px 16px}
  .field{margin-bottom:12px}
  .hint{font-size:13px}
  input[type=file],input[type=password]{padding:10px;font-size:15px}
  .check{flex-direction:column;gap:6px} .check label{font-size:14px}
  button{padding:14px 20px;font-size:15px}
}
</style></head><body><main>
<h1>Pinecrest email flow</h1>
<p class="lead">Upload a product list. Get 3 browse abandonment emails per product, each checked automatically.</p>
{% if error %}<p class="err">{{ error }}</p>{% endif %}
{% if ai_ready %}<p class="status">AI writer ready: {{ provider }} key found.</p>
{% else %}<p class="status off">No API key found. Emails will use templates unless you paste a key below.</p>{% endif %}
<form method="post" action="/run" enctype="multipart/form-data">
  <div class="field"><label for="csv">Product CSV
    <span class="hint">Columns: SKU, Name, Price (USD), Description, URL. Leave empty to use products.csv.</span></label>
    <input id="csv" name="csv" type="file" accept=".csv"></div>
  <div class="field"><label for="key">API key (optional)
    <span class="hint">Groq keys start with gsk_. Used for this run only and never saved.</span></label>
    <input id="key" name="key" type="password" autocomplete="off"></div>
  <div class="check"><input id="no_ai" name="no_ai" type="checkbox"><label for="no_ai">Do not use AI (template copy only)</label></div>
  <div class="check"><input id="demo" name="demo" type="checkbox"><label for="demo">Demo: plant mistakes to show the QA catching them</label></div>
  <button type="submit">Run</button>
</form></main></body></html>"""


def show_form(error=None):
    ai = get_ai("auto")
    return render_template_string(FORM, error=error, ai_ready=bool(ai),
                                  provider=ai["provider"].title() if ai else "")


@app.get("/")
def home():
    return show_form()


@app.post("/run")
def run():
    # 1. Which CSV? The uploaded one, or products.csv if nothing was uploaded.
    upload = request.files.get("csv")
    if upload and upload.filename:
        csv_path = Path(tempfile.mkdtemp()) / "input.csv"
        upload.save(csv_path)
    else:
        csv_path = HERE / "products.csv"

    try:
        products, warnings = load_products(csv_path)
    except ValueError as error:
        return show_form(error=str(error)), 400
    except UnicodeDecodeError:
        return show_form(error="The file could not be read. Save it as CSV (UTF-8) and try again."), 400
    if not products:
        return show_form(error="No usable product rows found. " + " ".join(warnings)), 400

    # 2. Which AI? A key typed in the form wins. Ticking "no AI" turns it off.
    ai = None if request.form.get("no_ai") else get_ai("auto", typed_key=request.form.get("key", "").strip())

    # 3. Run the workflow and return the report page.
    demo = bool(request.form.get("demo"))
    results = run_pipeline(products, ai, demo=demo)
    description = describe_run(results, ai, demo)
    if warnings:
        description += ". Skipped rows: " + "; ".join(warnings)
    return Response(render_html(results, description), mimetype="text/html")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)

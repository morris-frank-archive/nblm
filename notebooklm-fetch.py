# /// script
# requires-python = ">=3.11"
# dependencies = ["pycookiecheat"]
# ///
"""Fetch a NotebookLM Enterprise notebook's audio overview via the web UI's
undocumented batchexecute RPC (ca0cne), using Chrome's session cookies.
The public v1alpha API has no GET for audio overviews; this can break without notice.

Env:   NOTEBOOKLM_CHROME_PROFILE  Chrome profile dir logged in as the licensed user
Usage: uv run notebooklm-fetch.py <notebook-id> <project-number> <location> <out-dir> [--wait]
Writes <out-dir>/audio-overview.json and downloads the audio when a URL is present.
"""
import json, os, re, sys, time, urllib.parse, urllib.request
from pathlib import Path
from pycookiecheat import chrome_cookies

nb, project, loc, out = sys.argv[1:5]
wait = "--wait" in sys.argv
out = Path(out); out.mkdir(parents=True, exist_ok=True)
host = "https://notebook.cloud.google.com"
page = f"{host}/{loc}/notebook/{nb}?project={project}"
# Chrome profile dir of the licensed account, e.g. "Profile 9" (default: Default)
profile = os.environ.get("NOTEBOOKLM_CHROME_PROFILE", "Default")
jar = Path.home() / "Library/Application Support/Google/Chrome" / profile / "Cookies"
cookie = "; ".join(f"{k}={v}" for k, v in chrome_cookies(page, cookie_file=str(jar)).items())


def get(url, data=None):
    req = urllib.request.Request(url, data=data, headers={
        "Cookie": cookie, "User-Agent": "Mozilla/5.0", "X-Same-Domain": "1", "Origin": host,
        **({"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"} if data else {})})
    with urllib.request.urlopen(req) as r:
        return r.read().decode()


html = get(page)
tok = {k: (m.group(1) if (m := re.search(rf'"{k}":"([^"]+)"', html)) else None)
       for k in ("SNlM0e", "cfb2h", "FdrFJe")}
if not tok["SNlM0e"]:
    sys.exit("no session token in page; log in to notebook.cloud.google.com in Chrome")


def artifacts():
    inner = json.dumps([[2], nb, {"70000": f"projects/{project}/locations/{loc}/notebooks/{nb}"}])
    body = urllib.parse.urlencode({"f.req": json.dumps([[["ca0cne", inner, None, "generic"]]]),
                                   "at": tok["SNlM0e"]}).encode()
    qs = urllib.parse.urlencode({"rpcids": "ca0cne", "source-path": f"/{loc}/notebook/{nb}",
                                 "bl": tok["cfb2h"], "f.sid": tok["FdrFJe"], "hl": "en"})
    raw = get(f"{host}/{loc}/_/CloudNotebookLmUi/data/batchexecute?{qs}", body)
    for line in raw.splitlines():
        if line.startswith("[["):
            for e in json.loads(line):
                if e[:2] == ["wrb.fr", "ca0cne"] and e[2]:
                    return json.loads(e[2])
    sys.exit("unexpected batchexecute response")


def audio(payload):
    # Positional layout observed 2026-11-06: [id, title, ?, sources, type?, ?, [?, [.., lang], url, ...]]
    arts = payload[0] or []
    for a in arts:
        meta = a[6] if len(a) > 6 and isinstance(a[6], list) else []
        urls = [x for x in meta if isinstance(x, str) and x.startswith("https://")]
        if urls:
            return a, urls[0]
    return (arts[0] if arts else None), None


while True:
    payload = artifacts()
    art, url = audio(payload)
    if url or not wait:
        break
    print("audio not ready; retrying in 30s", file=sys.stderr)
    time.sleep(30)

(out / "audio-overview.json").write_text(json.dumps({"raw": payload}, indent=1))
if not art:
    sys.exit("no audio overview in notebook")
print(f"audio overview {art[0]}: {art[1]}", file=sys.stderr)
if url:
    dest = out / f"{art[0]}.audio"
    with urllib.request.urlopen(url) as r:
        ctype = r.headers.get("Content-Type", "")
        dest = dest.with_suffix({"audio/wav": ".wav", "audio/mp4": ".m4a", "audio/mpeg": ".mp3"}.get(ctype, ".bin"))
        dest.write_bytes(r.read())
    print(f"downloaded {dest}", file=sys.stderr)
else:
    print("no audio URL yet (still generating?)", file=sys.stderr)

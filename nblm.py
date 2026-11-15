"""nblm: sync NotebookLM Enterprise notebooks across accounts, optionally create one from files.

  nblm                        sync every account's notebooks into one combined folder
  nblm PATH [PATH ...]        sync, then create a notebook from the files (a folder = all its files)
       [-t TITLE] [-f EPISODE_FOCUS] [-l LANG] [-a ACCOUNT]

Accounts: accounts.toml next to this file (see accounts.example.toml), or $NBLM_ACCOUNTS.
Without it: the active gcloud account with $NOTEBOOKLM_PROJECT_NUMBER / $NOTEBOOKLM_LOCATION.
Output:   $NBLM_OUT (default ./notebooks next to this file): <notebook-id>/ + index.json.
API is Pre-GA (v1alpha); audio download uses the web UI's undocumented batchexecute RPC.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import tomllib
import urllib.parse
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("NBLM_OUT", HERE / "notebooks"))
MIME = {
    "pdf": "application/pdf",
    "txt": "text/plain",
    "md": "text/markdown",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "mp3": "audio/mpeg",
    "mpeg": "audio/mpeg",
    "wav": "audio/wav",
    "m4a": "audio/m4a",
    "aac": "audio/aac",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "mp4": "video/mp4",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
}
AUDIO_EXT = {"audio/wav": ".wav", "audio/mp4": ".m4a", "audio/mpeg": ".mp3"}


@dataclass(frozen=True)
class Account:
    project: str
    location: str = "global"
    email: str | None = None  # None = active gcloud account
    endpoint: str | None = None  # us|eu|global, default: location
    chrome_profile: str = "Default"  # Chrome profile dir logged in as this user (audio download)
    authuser: int | None = None  # Google account index inside that Chrome profile

    @property
    def label(self):
        return self.email or "active"

    @property
    def base(self):
        return f"v1alpha/projects/{self.project}/locations/{self.location}/notebooks"


def accounts() -> list[Account]:
    f = Path(os.environ.get("NBLM_ACCOUNTS", HERE / "accounts.toml"))
    if f.exists():
        return [Account(**a) for a in tomllib.loads(f.read_text())["account"]]
    if not (p := os.environ.get("NOTEBOOKLM_PROJECT_NUMBER")):
        sys.exit(f"no {f} and no NOTEBOOKLM_PROJECT_NUMBER")
    return [
        Account(
            p,
            os.environ.get("NOTEBOOKLM_LOCATION", "global"),
            endpoint=os.environ.get("NOTEBOOKLM_ENDPOINT_LOCATION"),
            chrome_profile=os.environ.get("NOTEBOOKLM_CHROME_PROFILE", "Default"),
        )
    ]


@cache
def token(a: Account) -> str:
    cmd = ["gcloud", "auth", "print-access-token", *([f"--account={a.email}"] if a.email else [])]
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()


def api(a: Account, method: str, path: str, body=None, data: bytes | None = None, headers=None):
    h = {"Authorization": f"Bearer {token(a)}", **(headers or {})}
    if body is not None:
        data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
    url = f"https://{a.endpoint or a.location}-discoveryengine.googleapis.com/{path}"
    try:
        with urlopen(Request(url, data=data, method=method, headers=h)) as r:
            return json.loads(r.read() or b"{}")
    except HTTPError as e:
        raise RuntimeError(f"{method} {path}: {e.code} {e.read().decode()[:400]}") from None


def web_url(a: Account, nb: str) -> str:
    q = {"project": a.project, **({"authuser": a.authuser} if a.authuser is not None else {})}
    return f"https://notebook.cloud.google.com/{a.location}/notebook/{nb}?{urllib.parse.urlencode(q)}"


# --- sync ---------------------------------------------------------------------------------------


def list_notebooks(a: Account) -> list[dict]:
    out, page = [], ""
    while True:
        r = api(a, "GET", f"{a.base}:listRecentlyViewed?pageSize=500" + (f"&pageToken={page}" if page else ""))
        out += r.get("notebooks", [])
        if not (page := r.get("nextPageToken")):
            return out


def fetch_audio(a: Account, nb: str, d: Path) -> Path | None:
    """Audio overview via the web UI's batchexecute RPC (ca0cne) with Chrome cookies; may break."""
    from pycookiecheat import chrome_cookies

    page = web_url(a, nb)
    jar = Path.home() / "Library/Application Support/Google/Chrome" / a.chrome_profile / "Cookies"
    cookie = "; ".join(f"{k}={v}" for k, v in chrome_cookies(page, cookie_file=str(jar)).items())
    host = "https://notebook.cloud.google.com"

    def get(url, data=None):
        h = {"Cookie": cookie, "User-Agent": "Mozilla/5.0", "X-Same-Domain": "1", "Origin": host}
        if data:
            h["Content-Type"] = "application/x-www-form-urlencoded;charset=UTF-8"
        with urlopen(Request(url, data=data, headers=h)) as r:
            return r.read().decode()

    html = get(page)
    tok = {
        k: (m.group(1) if (m := re.search(rf'"{k}":"([^"]+)"', html)) else None) for k in ("SNlM0e", "cfb2h", "FdrFJe")
    }
    if not tok["SNlM0e"]:
        raise RuntimeError(f"no web session for {a.label} in Chrome '{a.chrome_profile}'")
    inner = json.dumps([[2], nb, {"70000": f"projects/{a.project}/locations/{a.location}/notebooks/{nb}"}])
    body = urllib.parse.urlencode(
        {"f.req": json.dumps([[["ca0cne", inner, None, "generic"]]]), "at": tok["SNlM0e"]}
    ).encode()
    qs = {
        "rpcids": "ca0cne",
        "source-path": f"/{a.location}/notebook/{nb}",
        "bl": tok["cfb2h"],
        "f.sid": tok["FdrFJe"],
        "hl": "en",
        **({"authuser": a.authuser} if a.authuser is not None else {}),
    }
    raw = get(f"{host}/{a.location}/_/CloudNotebookLmUi/data/batchexecute?{urllib.parse.urlencode(qs)}", body)
    payload = next(
        (
            json.loads(e[2])
            for line in raw.splitlines()
            if line.startswith("[[")
            for e in json.loads(line)
            if e[:2] == ["wrb.fr", "ca0cne"] and e[2]
        ),
        None,
    )
    if payload is None:
        raise RuntimeError("unexpected batchexecute response")
    (d / "audio-overview.json").write_text(json.dumps({"raw": payload}, indent=1))
    # Positional layout observed 2026-11-06: [id, title, ?, sources, type?, ?, [?, [.., lang], url, ...]]
    for art in payload[0] or []:
        meta = art[6] if len(art) > 6 and isinstance(art[6], list) else []
        if url := next((x for x in meta if isinstance(x, str) and x.startswith("https://")), None):
            with urlopen(url) as r:
                dest = d / f"{art[0]}{AUDIO_EXT.get(r.headers.get('Content-Type', ''), '.bin')}"
                dest.write_bytes(r.read())
            return dest
    return None


def sync() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    index: dict[str, dict] = {}  # keyed by resource name: a notebook shared across accounts appears once
    for a in accounts():
        try:
            nbs = list_notebooks(a)
        except (RuntimeError, subprocess.CalledProcessError) as e:
            print(f"[{a.label}] skipped: {e}", file=sys.stderr)
            continue
        print(f"[{a.label}] {len(nbs)} notebooks", file=sys.stderr)
        for n in nbs:
            if (name := n["name"]) in index:
                index[name]["accounts"].append(a.label)
                continue
            nb, d = n["notebookId"], OUT / n["notebookId"]
            d.mkdir(exist_ok=True)
            try:
                n = api(a, "GET", f"{a.base}/{nb}")
                (d / "notebook.json").write_text(json.dumps(n, indent=2))
                audio = next((p for p in d.iterdir() if p.suffix in (".wav", ".m4a", ".mp3")), None)
                audio = audio or fetch_audio(a, nb, d)
            except Exception as e:  # one bad notebook or a missing web session must not stop the sync
                print(f"[{a.label}] {nb}: {e}", file=sys.stderr)
                audio = None
            body = n.get("notebook", n)
            index[name] = {
                "id": nb,
                "title": body.get("title"),
                "accounts": [a.label],
                "project": a.project,
                "location": a.location,
                "sources": len(body.get("sources", [])),
                "audio": audio and str(audio.relative_to(OUT)),
                "url": web_url(a, nb),
            }
            print(f"  {body.get('title')}{'  [audio]' if audio else ''}", file=sys.stderr)
    rows = sorted(index.values(), key=lambda r: (r["title"] or "").lower())
    (OUT / "index.json").write_text(
        json.dumps({"synced": datetime.now().isoformat(timespec="seconds"), "notebooks": rows}, indent=2)
    )
    print(f"{len(rows)} notebooks -> {OUT}", file=sys.stderr)


# --- create -------------------------------------------------------------------------------------


def collect(paths: list[str]) -> list[Path]:
    files = []
    for p in map(Path, paths):
        if p.is_dir():
            files += sorted(
                f for f in p.rglob("*") if f.is_file() and not any(s.startswith(".") for s in f.relative_to(p).parts)
            )
        elif p.is_file():
            files.append(p)
        else:
            sys.exit(f"not found: {p}")
    return files


def create(a: Account, paths: list[str], title: str | None, focus: str | None, lang: str) -> None:
    files = [
        f for f in collect(paths) if f.suffix[1:].lower() in MIME or print(f"skip (unsupported): {f}", file=sys.stderr)
    ]
    if not files:
        sys.exit("no supported files")
    if not title:
        p = Path(paths[0]).resolve()
        title = (p.name if p.is_dir() else p.stem) if len(paths) == 1 else f"nblm {datetime.now():%Y-%m-%d %H:%M}"
    nb = api(a, "POST", a.base, {"title": title})["notebookId"]
    print(f"[{a.label}] notebook {nb} ({title})", file=sys.stderr)

    ids = []
    for f in files:
        r = api(
            a,
            "POST",
            f"upload/{a.base}/{nb}/sources:uploadFile",
            data=f.read_bytes(),
            headers={
                "X-Goog-Upload-File-Name": f.name,
                "X-Goog-Upload-Protocol": "raw",
                "Content-Type": MIME[f.suffix[1:].lower()],
            },
        )
        ids.append(r["sourceId"]["id"])
        print(f"uploaded {f.name}", file=sys.stderr)

    for sid in ids:  # sources must finish processing before the audio overview is generated
        for _ in range(60):
            s = api(a, "GET", f"{a.base}/{nb}/sources/{sid}").get("settings", {}).get("status", "")
            if s == "SOURCE_STATUS_COMPLETE" or "FAIL" in s:
                if "FAIL" in s:
                    print(f"source {sid} failed: {s}", file=sys.stderr)
                break
            time.sleep(5)

    opts = {"languageCode": lang, **({"episodeFocus": focus} if focus else {})}
    ao = api(a, "POST", f"{a.base}/{nb}/audioOverviews", {"generationOptions": opts})
    print(
        f"audio overview: {ao.get('audioOverview', {}).get('status')} (next `nblm` run downloads it)", file=sys.stderr
    )
    webbrowser.open(web_url(a, nb))
    print(json.dumps(api(a, "GET", f"{a.base}/{nb}"), indent=2))


def main() -> None:
    ap = argparse.ArgumentParser(prog="nblm", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", help="files or folders for a new notebook (none = sync only)")
    ap.add_argument("-t", "--title")
    ap.add_argument("-f", "--focus", help="audio overview episode focus")
    ap.add_argument("-l", "--lang", default="en")
    ap.add_argument("-a", "--account", help="email of the account that creates the notebook (default: first)")
    args = ap.parse_args()
    sync()
    if args.paths:
        accs = accounts()
        a = next((x for x in accs if x.email == args.account), None) if args.account else accs[0]
        if not a:
            sys.exit(f"unknown account: {args.account}")
        create(a, args.paths, args.title, args.focus, args.lang)


if __name__ == "__main__":
    main()

#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["pycookiecheat"]
# ///
"""nblm: sync NotebookLM notebooks from every signed-in account into one folder; create one from files.

  nblm                        sync every account's notebooks into one combined folder
  nblm PATH [PATH ...]        sync, then create a notebook from the files (a folder = all its files,
                              a Zotero collection or item link = its PDFs)
       [-t TITLE] [-f EPISODE_FOCUS] [-l LANG] [-a ACCOUNT]
  nblm -r                     browse the last sync in fzf: open a notebook, play its audio, open its paper,
                              ctrl-s marks it for publishing (publish.json)
  nblm -p                     publish the marked notebooks' audio as an unlisted podcast page + RSS feed
                              ([publish] in accounts.toml: site checkout, bucket mirror, rclone remote, CDN)
  nblm -q                     sync, then work the Zotero tag queue: each item (a paper, or one PDF
                              attachment) tagged `nblm` gets a notebook and becomes `nblm:pending`;
                              a later run files its audio back and tags it `nblm:done`

Two kinds of account, both in accounts.toml next to this file (see accounts.example.toml):
  [[chrome]]      a Chrome profile; every Google account in its account switcher is synced from
                  notebook.google.com (consumer NotebookLM / Gemini Notebook) with its cookies; new
                  notebooks are created here (first account, or -a EMAIL) and shared by link
  [[enterprise]]  a gcloud account + project on the NotebookLM Enterprise API (v1alpha, Pre-GA);
                  creates the notebook when -a names its email
  [zotero]        the team Zotero group: PATH may be a zotero.org / zotero:// collection or item
                  link, and audio overviews are filed back as Audio Recordings Related to their papers
Without accounts.toml: Chrome profile $NOTEBOOKLM_CHROME_PROFILE, plus the active gcloud account on
$NOTEBOOKLM_PROJECT_NUMBER / $NOTEBOOKLM_LOCATION when that is set.
Output: $NBLM_OUT (default ./notebooks next to this file): <notebook-id>/ (+ summary.txt for web) + index.json.
"""

import argparse
import hashlib
import html
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from functools import cache
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HERE = Path(__file__).absolute().parent  # not resolve(): the repo-root symlink keeps ./accounts.toml
OUT = Path(os.environ.get("NBLM_OUT", HERE / "notebooks"))
WEB = "https://notebook.google.com"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140 Safari/537.36"
MAX_AUTHUSER = 10  # Google caps signed-in accounts per browser profile at 10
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


# --- accounts -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Enterprise:
    project: str
    location: str = "global"
    email: str | None = None  # None = active gcloud account
    endpoint: str | None = None  # us|eu|global, default: location
    chrome_profile: str | None = None  # signed in as `email`, for audio; default: the first [[chrome]]
    share: tuple[str, ...] = ()  # readers of every notebook filed in Zotero (tuple: Enterprise is a cache key)

    @property
    def label(self):
        return self.email or "active gcloud account"

    @property
    def base(self):
        return f"v1alpha/projects/{self.project}/locations/{self.location}/notebooks"


@dataclass(frozen=True)
class Chrome:
    profile: str = "Default"  # dir under ~/Library/Application Support/Google/Chrome
    skip: list[str] = field(default_factory=list)  # emails in the switcher not to sync


@cache
def load() -> tuple[list[Chrome], list[Enterprise], str | None]:
    """(chrome profiles, enterprise accounts, Zotero group id or None)."""
    f = Path(os.environ.get("NBLM_ACCOUNTS", HERE / "accounts.toml"))
    if f.exists():
        cfg = tomllib.loads(f.read_text())
        chrome = [Chrome(**c) for c in cfg.get("chrome", [])]
        ent = [Enterprise(**{**e, "share": tuple(e.get("share", ()))}) for e in cfg.get("enterprise", [])]
        return chrome, ent, (str(g) if (g := cfg.get("zotero", {}).get("group")) else None)
    chrome = [Chrome(os.environ.get("NOTEBOOKLM_CHROME_PROFILE", "Default"))]
    ent = []
    if p := os.environ.get("NOTEBOOKLM_PROJECT_NUMBER"):
        loc = os.environ.get("NOTEBOOKLM_LOCATION", "global")
        ent.append(Enterprise(p, loc, endpoint=os.environ.get("NOTEBOOKLM_ENDPOINT_LOCATION")))
    return chrome, ent, os.environ.get("ZOTERO_GROUP_ID")


# --- web: notebook.google.com through Chrome's cookies -------------------------------------------
# The web UI's undocumented batchexecute RPCs (LabsTailwindOrchestrationService); can break without
# notice. Payload layouts below were observed on 2026-11-16 (bl boq_cloud-ml-notebooklm-ui-unified).


@cache
def cookies(profile: str, host: str) -> str:
    from pycookiecheat import chrome_cookies

    jar = Path.home() / "Library/Application Support/Google/Chrome" / profile / "Cookies"
    return "; ".join(f"{k}={v}" for k, v in chrome_cookies(f"https://{host}/", cookie_file=str(jar)).items())


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


@dataclass
class Session:
    profile: str
    authuser: str  # switcher index or email (lh3 media hops accept only the index)
    email: str = ""
    tok: dict = field(default_factory=dict)
    origin: str = WEB  # or the enterprise app, https://notebook.cloud.google.com
    prefix: str = ""  # enterprise: /go/<location>
    page: dict = field(default_factory=dict)  # extra page query, e.g. {"project": ...}
    last: str = ""  # id of the last rpc sent

    def get(self, url: str, data: bytes | None = None, ctype: str | None = None, headers=None, out=None) -> bytes:
        """Follow redirects by hand: audio hops notebook -> lh3.googleusercontent -> lh3.google ->
        drum.usercontent, and each host needs its own cookies plus the account index.
        `out`, a dict, receives the response headers."""
        for _ in range(8):
            host = urllib.parse.urlsplit(url).hostname or ""
            if host == "accounts.google.com":
                raise RuntimeError(f"signed out; open {self.origin} in Chrome to sign in again")
            if host.endswith(".google.com") and not host.startswith("notebook.") and "authuser=" not in url:
                url += ("&" if "?" in url else "?") + f"authuser={self.authuser}"
            h = {"Cookie": cookies(self.profile, host), "User-Agent": UA, "X-Same-Domain": "1", "Origin": self.origin}
            if ctype:
                h["Content-Type"] = ctype
            try:
                with _opener.open(Request(url, data=data, headers=h | (headers or {})), timeout=300) as r:
                    if out is not None:
                        out.update({k.lower(): v for k, v in r.headers.items()})
                    return r.read()
            except HTTPError as e:
                if e.code not in (301, 302, 303, 307, 308) or not e.headers.get("Location"):
                    raise
                url = urllib.parse.urljoin(url, e.headers["Location"])
                data = data if e.code in (307, 308) else None
        raise RuntimeError("too many redirects")

    def open(self) -> "Session":
        q = urllib.parse.urlencode(self.page | {"authuser": self.authuser})
        html = self.get(f"{self.origin}{self.prefix}/?{q}").decode()
        self.tok = {k: (m.group(1) if (m := re.search(rf'"{k}":"([^"]*)"', html)) else "") for k in TOKENS}
        if not self.tok["SNlM0e"]:
            raise RuntimeError("no session token in page")
        self.email = self.tok["oPEP7c"]
        return self

    def rpc(self, rpcid: str, inner: list):
        self.last = rpcid  # create names it when a payload does not parse
        body = urllib.parse.urlencode(
            {"f.req": json.dumps([[[rpcid, json.dumps(inner), None, "generic"]]]), "at": self.tok["SNlM0e"]}
        ).encode()
        qs = urllib.parse.urlencode(
            {"rpcids": rpcid, "source-path": f"{self.prefix}/", "bl": self.tok["cfb2h"], "f.sid": self.tok["FdrFJe"]}
            | {"hl": "en", "authuser": self.authuser}
        )
        raw = self.get(f"{self.origin}{self.prefix}/_/LabsTailwindUi/data/batchexecute?{qs}", body, FORM).decode()
        for e in json.loads(raw.split("\n", 1)[1]):  # strip the )]}' guard line
            if e[:2] == ["wrb.fr", rpcid]:
                if e[2] is None:  # e[5]: [code, _, [[ErrorInfo type, [reason]]]]
                    why = re.findall(r"'([A-Z_]{4,})'", str(e[5])) or [str(e[5])[:200]]
                    raise RuntimeError(f"{rpcid}: {', '.join(why)}")
                return json.loads(e[2])
        raise RuntimeError(f"{rpcid}: unexpected response")


TOKENS = ("SNlM0e", "cfb2h", "FdrFJe", "oPEP7c")  # csrf, build label, session id, signed-in email
FORM = "application/x-www-form-urlencoded;charset=UTF-8"


def discover(c: Chrome) -> list[Session]:
    """Every account in the profile's switcher: authuser 0, 1, ... until an index falls back to a
    seen account (Google serves authuser 0 for an unused index)."""
    found, seen = [], set()
    for i in range(MAX_AUTHUSER):
        try:
            s = Session(c.profile, str(i)).open()
        except RuntimeError as e:  # one signed-out account must not hide the ones after it
            print(f"[chrome {c.profile} #{i}] skipped: {e}", file=sys.stderr)
            continue
        if s.email in seen:
            break
        seen.add(s.email)
        if s.email not in c.skip:
            found.append(s)
    return found


def web_audio(s: Session, art: list, d: Path) -> Path | None:
    # art: [id, title, type (1 = audio), sources, status (3 = ready), _, [_, opts, url, url, ...]]
    # consumer: art[6][5] = [[url, kind, mime], ...]; enterprise: art[6][2] = signed storage.googleapis URL
    if art[2] != 1 or art[4] != 3 or len(art) < 7 or not isinstance(art[6], list):
        return None
    if done := next(d.glob(f"{art[0]}.*"), None):
        return done
    media = art[6][5] if len(art[6]) > 5 and isinstance(art[6][5], list) else []
    url = next((m[0] for m in media if len(m) > 2 and m[2] == "audio/mp4"), None)
    url = url or next((x for x in art[6] if isinstance(x, str) and x.startswith("https://")), None)
    if not url:
        return None
    data = s.get(url)
    ext = (
        ".wav" if data[:4] == b"RIFF" else ".mp3" if data[:3] == b"ID3" else ".m4a" if data[4:8] == b"ftyp" else ".bin"
    )
    dest = d / f"{art[0]}{ext}"
    dest.write_bytes(data)
    return dest


def sync_web(s: Session, index: dict) -> None:
    nbs = (s.rpc("wXbhsf", [None, 1, None, [2]]) or [None])[0] or []
    print(f"[{s.email}] {len(nbs)} notebooks", file=sys.stderr)
    mine = set(json.loads(f.read_text())) if (f := OUT / "created.json").exists() else set()
    for n in nbs:
        # n: [title, sources [[[id], name, meta, ...]], id, emoji, _, meta, ...]
        try:
            sync_web_one(s, n, index, mine)
        except Exception as e:
            print(f"  {n[0] if n else n}: {type(e).__name__}: {e}", file=sys.stderr)


def sync_web_one(s: Session, n: list, index: dict, mine: set) -> None:
    title, sources, nb = n[0], n[1] or [], n[2]
    if nb in index:
        index[nb]["accounts"].append(s.email)
        return
    d = OUT / nb
    d.mkdir(exist_ok=True)
    (d / "notebook.json").write_text(json.dumps({"raw": n}, indent=1, ensure_ascii=False))
    audio, arts = [], []
    try:
        arts = (s.rpc("gArtLc", [[2], nb, 'NOT artifact.status = "ARTIFACT_STATUS_SUGGESTED"']) or [None])[0] or []
        (d / "artifacts.json").write_text(json.dumps({"raw": arts}, indent=1, ensure_ascii=False))
        audio = [p for a in arts if (p := web_audio(s, a, d))]
    except (RuntimeError, OSError) as e:
        print(f"  {title}: artifacts: {e}", file=sys.stderr)
    try:
        if text := web_summary(s, nb):
            (d / "summary.txt").write_text(text + "\n")
    except (RuntimeError, OSError) as e:
        print(f"  {title}: summary: {e}", file=sys.stderr)
    r = index[nb] = row(nb, title, s.email, "web", len(sources), audio, f"{WEB}/notebook/{nb}?authuser={s.email}")
    print(f"  {title}{f'  [{len(audio)} audio]' if audio else ''}", file=sys.stderr)
    keys = sorted({m.group(1) for src in sources if isinstance(src[1], str) and (m := ZKEY.match(src[1]))})
    if (group := load()[2]) and keys:
        try:
            r["zotero"] = [{"key": k, "url": zotero_url(group, k)} for k in keys]
            if audio and nb in mine:  # only notebooks nblm created (created.json); hand-made ones stay untouched
                try:  # link-public, so the URL filed in Zotero opens for the team
                    web_share(s, nb)
                except RuntimeError as e:  # e.g. a Workspace admin forbids link sharing
                    print(f"  {title}: not shared: {e}", file=sys.stderr)
                summary = f.read_text().strip() if (f := d / "summary.txt").exists() else ""
                names = {a[0]: a[1] for a in arts}
                writeback(group, keys, audio, names, d, f"{WEB}/notebook/{nb}", "NotebookLM", summary)
        except (RuntimeError, OSError, subprocess.CalledProcessError) as e:
            print(f"  {title}: zotero: {e}", file=sys.stderr)


# Create, share and summary RPCs, observed 2026-11-24. CTX is the client context every one of them
# carries as it was sent by the UI.
CTX = [2, None, [1], [1, None, None, None, None, None, None, None, None, None, [1, 3]]]


def web_summary(s: Session, nb: str) -> str:
    """The notebook's generated summary (the chat panel's .summary-content box), in Markdown.
    VfAZjd -> [[[summary], [[question, prompt], ...], ...], id]."""
    r = s.rpc("VfAZjd", [nb, CTX])
    return (r and r[0] and r[0][0] and r[0][0][0]) or ""


def plain(md: str) -> str:
    """Markdown headings, **bold**/__bold__ and *em* to plain text (Zotero abstracts are plain)."""
    s = re.sub(r"^#{1,6}\s+", "", md, flags=re.M)
    s = re.sub(r"(\*\*|__)(.+?)\1", r"\2", s)
    return re.sub(r"(?<![*\w])\*(?![\s*])(.+?)(?<![\s*])\*(?![*\w])", r"\1", s)


def web_share(s: Session, nb: str) -> None:
    """Anyone with the link can view; idempotent. QDyure [[[nb, None, [1 = anyone with a link, 0]]], 1, None, CTX].
    A Workspace whose admin forbids link sharing answers BLOCKED_BY_ADMIN_POLICY (soilytix.com does)."""
    try:
        s.rpc("QDyure", [[[nb, None, [1, 0]]], 1, None, CTX])
    except RuntimeError as e:
        if "BLOCKED_BY_ADMIN_POLICY" in str(e):
            raise RuntimeError(f"{s.email}'s Workspace admin does not allow sharing notebooks by link") from None
        raise


def web_upload(s: Session, nb: str, f: Path) -> str:
    """o4cbdc registers the source and returns its id; the bytes then go up as a Google resumable
    upload to /upload/_/ keyed by notebook, name and source id."""
    r = s.rpc("o4cbdc", [[[f.name, 3]], nb, CTX])
    sid = r[0][0][0][0]
    data, hdr = f.read_bytes(), {}
    meta = json.dumps({"PROJECT_ID": nb, "SOURCE_NAME": f.name, "SOURCE_ID": sid}).encode()
    start = {
        "x-goog-upload-command": "start",
        "x-goog-upload-protocol": "resumable",
        "x-goog-upload-header-content-length": str(len(data)),
    }
    s.get(f"{WEB}/upload/_/?authuser={s.authuser}", meta, FORM, start, hdr)
    if not (url := hdr.get("x-goog-upload-url")):
        raise RuntimeError(f"upload {f.name}: no upload URL")
    s.get(
        url,
        data,
        "application/octet-stream",
        {"x-goog-upload-command": "upload, finalize", "x-goog-upload-offset": "0"},
    )
    return sid


def web_create(s: Session, files: list[Path], title: str, focus: str | None, lang: str) -> str:
    nb = s.rpc("CCqFvf", ["", None, None, CTX])[2]
    s.rpc("s0tc2d", [nb, [[None, None, None, [None, title]]], CTX])
    print(f"[{s.email}] notebook {nb} ({title})", file=sys.stderr)
    ids = []
    for f in files:
        ids.append(web_upload(s, nb, f))
        print(f"uploaded {f.name}", file=sys.stderr)
    # rLM1Ne (get notebook): [[title, [[[id], name, meta, [_, status]], ...], ...]]; 2 = ready, 1/5 = processing
    for _ in range(120):
        srcs = (s.rpc("rLM1Ne", [nb, None, CTX, None, 1, [[None, None, []]]]) or [[None, []]])[0][1] or []
        state = {x[0][0]: (x[3] or [None, None])[1] for x in srcs}
        if all(state.get(i) not in (1, 5, None) for i in ids):
            break
        time.sleep(5)
    if bad := [i for i in ids if state.get(i) != 2]:
        print(
            f"sources not ready ({', '.join(f'{i}: {state.get(i)}' for i in bad)}); audio may miss them",
            file=sys.stderr,
        )
    # R7cb6c (create artifact), type 1 = audio; [focus, 2, None, sources, lang, None, 1 = deep dive]
    ctx = [
        2,
        None,
        None,
        [1, None, None, None, None, None, None, None, None, None, [1]],
        [[1, 25, 4, 8, 10, 14, 2, 3, 6]],
    ]
    opts = [focus or "", 2, None, [[i] for i in ids], lang, None, 1]
    art = s.rpc("R7cb6c", [ctx, nb, [None, None, 1, [[[i]] for i in ids], None, None, [None, opts]]])
    print(f"audio overview: started {art[0][0]}", file=sys.stderr)
    return nb


# --- enterprise: NotebookLM Enterprise API ---------------------------------------------------------


@cache
def token(a: Enterprise) -> str:
    cmd = ["gcloud", "auth", "print-access-token", *([f"--account={a.email}"] if a.email else [])]
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()


def api(a: Enterprise, method: str, path: str, body=None, data: bytes | None = None, headers=None):
    h = {"Authorization": f"Bearer {token(a)}", **(headers or {})}
    if body is not None:
        data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
    url = f"https://{a.endpoint or a.location}-discoveryengine.googleapis.com/{path}"
    try:
        with urlopen(Request(url, data=data, method=method, headers=h), timeout=120) as r:
            return json.loads(r.read() or b"{}")
    except HTTPError as e:
        text = e.read().decode()
        try:  # Google error envelope: show its message, not the raw JSON
            text = json.loads(text)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            text = text[:400]
        raise RuntimeError(f"{method} {path}: {e.code} {text}") from None


def ent_url(a: Enterprise, nb: str) -> str:
    return f"https://notebook.cloud.google.com/{a.location}/notebook/{nb}?project={a.project}"


def share(a: Enterprise, nb: str) -> None:
    """Make the notebook readable by `a.share`, so its link in Zotero opens for the team and not only
    for its owner. The API shares with named accounts only (no link or domain sharing, v1alpha)."""
    if not a.share:
        raise RuntimeError(f"no share list for {a.label}: its notebook links would open only for the owner")
    roles = [{"email": e, "role": "PROJECT_ROLE_READER"} for e in a.share]
    api(a, "POST", f"{a.base}/{nb}:share", {"accountAndRoles": roles, "notifyViaEmail": False})


def ent_session(a: Enterprise) -> Session:
    """The enterprise web app, for audio: the API has no audio GET. Its artifact RPC is ca0cne, not
    the consumer gArtLc (observed 2026-11-16)."""
    chrome = load()[0]
    profile = a.chrome_profile or (chrome[0].profile if chrome else "Default")
    org = "https://notebook.cloud.google.com"
    return Session(profile, a.email or "0", origin=org, prefix=f"/go/{a.location}", page={"project": a.project}).open()


def sync_enterprise(a: Enterprise, index: dict) -> None:
    try:
        web = ent_session(a)
    except Exception as e:  # metadata still syncs without the web session
        print(f"[{a.label}] no audio: {e}", file=sys.stderr)
        web = None
    nbs, page = [], ""
    while True:
        r = api(a, "GET", f"{a.base}:listRecentlyViewed?pageSize=500" + (f"&pageToken={page}" if page else ""))
        nbs += r.get("notebooks", [])
        if not (page := r.get("nextPageToken")):
            break
    print(f"[{a.label} · {a.project}] {len(nbs)} enterprise notebooks", file=sys.stderr)
    for n in nbs:
        try:
            sync_enterprise_one(a, web, n, index)
        except Exception as e:
            print(f"  {n.get('notebookId')}: {type(e).__name__}: {e}", file=sys.stderr)


def sync_enterprise_one(a: Enterprise, web: Session | None, n: dict, index: dict) -> None:
    nb = n["notebookId"]
    if nb in index:
        index[nb]["accounts"].append(a.label)
        return
    try:
        n = api(a, "GET", f"{a.base}/{nb}")
    except RuntimeError as e:
        print(f"  {nb}: {e}", file=sys.stderr)
    d = OUT / nb
    d.mkdir(exist_ok=True)
    (d / "notebook.json").write_text(json.dumps(n, indent=2, ensure_ascii=False))
    body = n.get("notebook", n)
    title, audio, arts = body.get("title"), [], []
    if web:
        try:
            ctx = {"70000": f"projects/{a.project}/locations/{a.location}/notebooks/{nb}"}
            arts = (web.rpc("ca0cne", [[2], nb, ctx]) or [None])[0] or []
            (d / "artifacts.json").write_text(json.dumps({"raw": arts}, indent=1, ensure_ascii=False))
            audio = [p for art in arts if (p := web_audio(web, art, d))]
        except (RuntimeError, OSError) as e:
            print(f"  {title}: artifacts: {e}", file=sys.stderr)
    r = index[nb] = row(nb, title, a.label, "enterprise", len(body.get("sources", [])), audio, ent_url(a, nb))
    print(f"  {title}{f'  [{len(audio)} audio]' if audio else ''}", file=sys.stderr)
    if group := load()[2]:
        keys = sorted({m.group(1) for src in body.get("sources", []) if (m := ZKEY.match(src.get("title", "")))})
        names = {art[0]: art[1] for art in arts}
        try:
            r["zotero"] = [{"key": k, "url": zotero_url(group, k)} for k in keys]
            if keys and audio:
                share(a, nb)
                writeback(group, keys, audio, names, d, r["url"], "NotebookLM Enterprise")
        except (RuntimeError, OSError) as e:
            print(f"  {title}: zotero: {e}", file=sys.stderr)


# --- zotero: the team group library ----------------------------------------------------------------
# Sources uploaded from Zotero are named "<item key> · <author year> · <title>.pdf", so a notebook's
# sources map back to Zotero items on every sync.

ZKEY = re.compile(r"^([A-Z0-9]{8})(?: · |  )")  # NotebookLM drops the "·" from upload names
ZAPI = "https://api.zotero.org"
DISCLAIMER = "AI-generated NotebookLM audio overview, not a publication."


def zot(method: str, path: str, body=None, data: bytes | None = None, headers=None, raw=False):
    if not (key := os.environ.get("ZOTERO_API_KEY")):
        raise RuntimeError("ZOTERO_API_KEY is not set")
    h = {"Zotero-API-Key": key, "Zotero-API-Version": "3", **(headers or {})}
    if body is not None:
        data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
    url = path if path.startswith("https://") else f"{ZAPI}{path}"
    try:
        with urlopen(Request(url, data=data, method=method, headers=h), timeout=120) as r:
            out = r.read()
            return out if raw else json.loads(out or b"null")
    except HTTPError as e:
        raise RuntimeError(f"zotero {method} {path}: {e.code} {e.read().decode()[:300]}") from None


@cache
def zotero_slug(group: str) -> str:
    return re.sub(r"\W+", "_", zot("GET", f"/groups/{group}")["data"]["name"].strip().lower())


def zotero_url(group: str, key: str) -> str:
    return f"https://www.zotero.org/groups/{group}/{zotero_slug(group)}/items/{key}/library"


def zotero_ref(arg: str) -> tuple[str, str, str] | None:
    """(group, 'collections'|'items', key) for a zotero.org or zotero://select link, else None."""
    m = re.search(r"groups/(\d+)/(?:[^/]+/)?(collections|items)/([A-Z0-9]{8})", arg)
    return m.groups() if m and ("zotero.org" in arg or arg.startswith("zotero://")) else None


def zotero_pdfs(group: str, kind: str, key: str, into: Path) -> tuple[str, list[Path]]:
    """Download the main PDF of each item behind a collection or item link; returns (name, files)."""
    g = f"/groups/{group}"
    if kind == "items":
        items, name = [zot("GET", f"{g}/items/{key}")], None
    else:
        items, start = [], 0
        while batch := zot("GET", f"{g}/collections/{key}/items/top?limit=100&start={start}"):
            items, start = items + batch, start + 100
        name = zot("GET", f"{g}/collections/{key}")["data"]["name"]
    files = []
    for it in items:
        d = it["data"]
        if d["itemType"] != "attachment":
            pdf = pick_pdf(zot("GET", f"{g}/items/{d['key']}/children"))
        else:  # a single attachment: exactly that one, named after its paper
            pdf = pick_pdf([it])
            d = zot("GET", f"{g}/items/{d['parentItem']}")["data"] if d.get("parentItem") else d
        name = name or d.get("title")  # item link: the paper's title, also for one of its attachments
        if not pdf:
            print(f"skip (no stored PDF): {d['key']} {d.get('title', '')[:60]}", file=sys.stderr)
            continue
        creators = d.get("creators") or [{}]
        who = creators[0].get("lastName") or creators[0].get("name") or "Anon"
        year = (re.search(r"\d{4}", d.get("date", "")) or [""])[0]
        label = re.sub(r'[/\\:*?"<>|]', " ", f"{d['key']} · {who} {year} · {d.get('title', '')}")[:150].strip()
        f = into / f"{label}.pdf"
        f.write_bytes(zot("GET", f"{g}/items/{pdf['key']}/file", raw=True))
        files.append(f)
    return name or key, files


def pick_pdf(kids: list[dict], cap: int = 50_000_000) -> dict | None:
    """The stored PDF to upload: the largest (a full text beats a first-page excerpt) unless it is over
    `cap` and a smaller one exists (an image-heavy scan of the same paper). Equal or unknown sizes: first."""
    pdfs = [
        c
        for c in kids
        if c["data"].get("contentType") == "application/pdf"
        and c["data"].get("linkMode") in ("imported_file", "imported_url")
    ]
    size = lambda c: (c.get("links", {}).get("enclosure") or {}).get("length") or 0  # noqa: E731
    return max([c for c in pdfs if size(c) <= cap] or pdfs, key=size, default=None)


def compact(src: Path) -> Path:
    """Enterprise overviews arrive as ~65 MB WAV; Zotero group storage is a paid quota, so attach a
    64 kbit/s AAC copy (~11 MB for 23 min) made with macOS's afconvert. Other formats, or no afconvert: as is."""
    dst = src.with_name(f"zotero-{src.stem}.m4a")
    if src.suffix != ".wav" or not shutil.which("afconvert"):
        return src
    if not dst.exists():
        subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", "-b", "64000", str(src), str(dst)], check=True)
    return dst


def transcript(a: Path) -> Path:
    """Speaker-labelled Markdown transcript via cappy (OpenRouter), with its provenance frontmatter."""
    dst = a.with_name(f"{a.stem}.transcript.md")
    if not dst.exists():
        out = subprocess.run(["cappy", "recording", "transcribe", str(a)], check=True, capture_output=True, text=True)
        dst.write_text(out.stdout)
    return dst


TRANSCRIPT_TYP = """#let d = json("t.json")
#set document(title: d.title)
#set page(paper: "a4", margin: (x: 2.4cm, y: 2.2cm), numbering: "1", number-align: right)
#set text(font: ("Inter", "Helvetica"), size: 10pt, fill: rgb("#1f2328"))
#set par(leading: 0.62em, spacing: 0.9em)
#text(size: 15pt, weight: "semibold", d.title)
#v(-0.4em)
#text(size: 8.5pt, fill: rgb("#6e7781"), d.note)
#line(length: 100%, stroke: 0.4pt + rgb("#d0d7de"))
#for (who, said) in d.turns [
  #grid(columns: (1.4em, 1fr), gutter: 0.6em,
    text(size: 8.5pt, weight: "semibold", fill: rgb("#6e7781"), who), said)
]
"""


def turns(md: Path) -> list[list[str]]:
    """[speaker, line] pairs of a cappy transcript, frontmatter and mario comments dropped."""
    body = re.sub(r"\A---\n.*?\n---\n|<!--.*?-->", "", md.read_text(), flags=re.S)
    return [list(m.groups()) for m in re.finditer(r"^(\w{1,3}): (.+)$", body, re.M)]


def transcript_pdf(md: Path, title: str, note: str) -> Path:
    """The Markdown transcript as a plain A4 PDF (Inter, speaker gutter) that Zotero's reader opens; needs typst."""
    dst = md.with_suffix(".pdf")
    if not dst.exists():
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "t.json").write_text(json.dumps({"title": title, "note": note, "turns": turns(md)}))
            (Path(t) / "t.typ").write_text(TRANSCRIPT_TYP)
            subprocess.run(["typst", "compile", "t.typ", str(dst.resolve())], cwd=t, check=True, capture_output=True)
    return dst


def upload(g: str, parent: str, title: str, make, fname: str, ctype: str) -> str:
    """Attach the file `make()` returns under `parent` unless a child with this filename already holds
    a file (then `make` is not called); a child left without one by an interrupted run is reused."""
    kids = {c["data"].get("filename"): c["data"] for c in zot("GET", f"{g}/items/{parent}/children")}
    if (k := kids.get(fname)) and k.get("md5"):
        return k["key"]
    f = make()
    if not (ak := k and k["key"]):
        att = {"itemType": "attachment", "parentItem": parent, "linkMode": "imported_file", "title": title}
        r = zot("POST", f"{g}/items", [{**att, "contentType": ctype, "filename": fname, "tags": []}])
        if not (ak := (r.get("success") or {}).get("0")):
            raise RuntimeError(f"create attachment: {r.get('failed')}")
    data, form = f.read_bytes(), {"Content-Type": FORM.split(";")[0], "If-None-Match": "*"}
    md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()  # Zotero asks for md5
    meta = {"md5": md5, "filename": fname, "filesize": len(data), "mtime": int(f.stat().st_mtime * 1000)}
    auth = zot("POST", f"{g}/items/{ak}/file", data=urllib.parse.urlencode(meta).encode(), headers=form)
    if not auth.get("exists"):
        up = auth["prefix"].encode() + data + auth["suffix"].encode()
        with urlopen(Request(auth["url"], data=up, headers={"Content-Type": auth["contentType"]}), timeout=600):
            pass
        zot("POST", f"{g}/items/{ak}/file", data=f"upload={auth['uploadKey']}".encode(), headers=form, raw=True)
    return ak


def relate(g: str, key: str, other: str) -> None:
    """Add `other` to `key`'s Related list. Zotero shows a relation only from the side that holds it,
    so callers relate both ways (the desktop client does the same)."""
    item = zot("GET", f"{g}/items/{key}")
    rel = dict(item["data"].get("relations") or {})
    cur = rel.get("dc:relation", [])
    cur = [cur] if isinstance(cur, str) else cur
    if (uri := f"http://zotero.org{g}/items/{other}") in cur:
        return
    rel["dc:relation"] = [*cur, uri]
    hdr = {"If-Unmodified-Since-Version": str(item["version"])}
    zot("PATCH", f"{g}/items/{key}", {"relations": rel}, headers=hdr, raw=True)


def writeback(
    group: str, keys: list[str], audio: list[Path], names: dict, d: Path, nb_url: str, label: str, summary: str = ""
) -> None:
    """File each audio overview as its own Zotero item: an "Audio Recording" whose URL is the notebook,
    holding the audio and its transcript, and Related both ways to every paper the notebook used. One
    copy serves any number of papers. zotero.json maps audio file -> recording key, and a recording is
    marked complete only once every step landed, so an interrupted run resumes instead of duplicating."""
    if not keys or not audio:
        return
    if not shutil.which("cappy"):
        raise RuntimeError("cappy is not installed; it writes the transcripts (see the cappy skill)")
    done_f = d / "zotero.json"
    done = json.loads(done_f.read_text()) if done_f.exists() else {}
    g = f"/groups/{group}"
    for src in audio:
        if (rec := done.get(src.name)) and rec.get("complete"):
            continue
        title = names.get(src.stem) or src.stem
        a = compact(src)
        if not (rk := (rec or {}).get("key")):  # zotero.json may be gone (new $NBLM_OUT): ask Zotero too
            q = urllib.parse.quote(title)
            same = zot("GET", f"{g}/items?itemType=audioRecording&qmode=titleCreatorYear&q={q}&limit=100")
            rk = next((i["key"] for i in same if (i["data"]["url"], i["data"]["title"]) == (nb_url, title)), None)
        if not rk:
            item = {
                "itemType": "audioRecording",
                "title": title,
                "creators": [
                    {"creatorType": "performer", "name": "NotebookLM"}
                ],  # performer: audioRecording's primary role
                "abstractNote": "\n\n".join(filter(None, [DISCLAIMER, plain(summary)])),
                "audioRecordingFormat": a.suffix.lstrip("."),
                "label": label,
                "date": time.strftime("%Y-%m-%d", time.localtime(src.stat().st_mtime)),
                "url": nb_url,
                "tags": [],
            }
            r = zot("POST", f"{g}/items", [item])
            if not (rk := (r.get("success") or {}).get("0")):
                raise RuntimeError(f"create recording: {r.get('failed')}")
            done[src.name] = {"key": rk}
            done_f.write_text(json.dumps(done, indent=1))
        stem = re.sub(r"\W+", "_", title).strip("_")[:100]
        ctype = {".m4a": "audio/x-m4a", ".wav": "audio/wav", ".mp3": "audio/mpeg"}.get(a.suffix, "audio/mpeg")
        upload(g, rk, "Audio", lambda a=a: a, stem + a.suffix, ctype)
        note = f"Transcript of an AI-generated NotebookLM audio overview, not a publication. Sources: {', '.join(keys)}"
        upload(
            g,
            rk,
            "Transcript",
            lambda a=a, t=title, n=note: transcript_pdf(transcript(a), t, n),
            stem + ".pdf",
            "application/pdf",
        )
        for k in keys:
            relate(g, rk, k)
            relate(g, k, rk)
        done[src.name] = {"key": rk, "complete": True}
        done_f.write_text(json.dumps(done, indent=1))
        print(f"  zotero: filed “{title}” as {rk}, related to {', '.join(keys)}", file=sys.stderr)


def retag(g: str, key: str, old: str, new: str) -> None:
    item = zot("GET", f"{g}/items/{key}")
    tags = [t for t in item["data"]["tags"] if t["tag"] != old] + [{"tag": new}]
    hdr = {"If-Unmodified-Since-Version": str(item["version"])}
    zot("PATCH", f"{g}/items/{key}", {"tags": tags}, headers=hdr, raw=True)


def filed(g: str, key: str) -> bool:
    """Whether the paper behind `key` (an item or one of its attachments) is Related to an audio recording."""
    d = zot("GET", f"{g}/items/{key}")["data"]
    if d.get("parentItem"):
        d = zot("GET", f"{g}/items/{d['parentItem']}")["data"]
    rel = (d.get("relations") or {}).get("dc:relation", [])
    keys = [u.rsplit("/", 1)[1] for u in ([rel] if isinstance(rel, str) else rel) if f"{g}/items/" in u]
    return bool(keys) and any(
        i["data"]["itemType"] == "audioRecording" for i in zot("GET", f"{g}/items?itemKey={','.join(keys[:50])}")
    )


def queue(group: str, account: str | None, focus: str | None, lang: str) -> None:
    """The Zotero tag queue: an item (paper or single attachment) tagged `nblm` gets a notebook and
    becomes `nblm:pending`; once the sync before this has filed its audio, it becomes `nblm:done`.
    queue.json maps item key -> notebook id."""
    g, state_f = f"/groups/{group}", OUT / "queue.json"
    state = json.loads(state_f.read_text()) if state_f.exists() else {}
    idx = OUT / "index.json"
    audio = {r["id"]: r["audio"] for r in json.loads(idx.read_text())["notebooks"]} if idx.exists() else {}
    for tag in ("nblm:pending", "nblm"):
        items, start = [], 0
        while batch := zot("GET", f"{g}/items?tag={urllib.parse.quote(tag)}&limit=100&start={start}"):
            items, start = items + batch, start + 100
        for it in items:
            key, title = it["key"], it["data"].get("title", "")[:60]
            try:
                if filed(g, key):
                    retag(g, key, tag, "nblm:done")
                    print(f"queue: {key} {title}: done", file=sys.stderr)
                elif tag == "nblm:pending":  # reported, not retagged: audio can take a while
                    age = datetime.now(UTC) - datetime.fromisoformat(it["data"]["dateModified"])
                    if age > timedelta(hours=2) and not audio.get(nb := state.get(key)):
                        print(
                            f"queue: {key} {title}: pending {age // timedelta(hours=1)} h, no audio in {nb}",
                            file=sys.stderr,
                        )
                elif tag == "nblm":
                    nb = state.get(key) or create(account, [zotero_url(group, key)], None, focus, lang)[1]
                    state[key] = nb
                    state_f.write_text(json.dumps(state, indent=1))
                    retag(g, key, tag, "nblm:pending")
                    print(f"queue: {key} {title}: notebook {nb}", file=sys.stderr)
            except (Exception, SystemExit) as e:  # SystemExit: collect() on a missing path
                print(f"queue: {key} {title}: {type(e).__name__}: {e}", file=sys.stderr)


# --- sync ---------------------------------------------------------------------------------------


def row(nb, title, account, backend, sources, audio, url) -> dict:
    return {
        "id": nb,
        "title": title,
        "accounts": [account],
        "backend": backend,
        "sources": sources,
        "audio": [str(p.relative_to(OUT)) for p in audio],
        "url": url,
    }


def sync() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    index: dict[str, dict] = {}  # keyed by notebook id: one shared with several accounts appears once
    chrome, ent, _ = load()
    for c in chrome:
        try:
            sessions = discover(c)
        except Exception as e:  # e.g. no such Chrome profile, Keychain access refused
            print(f"[chrome {c.profile}] skipped: {e}", file=sys.stderr)
            continue
        for s in sessions:
            try:
                sync_web(s, index)
            except (RuntimeError, OSError) as e:
                print(f"[{s.email}] skipped: {e}", file=sys.stderr)
    for a in ent:
        try:
            sync_enterprise(a, index)
        except (RuntimeError, OSError, subprocess.CalledProcessError) as e:
            print(f"[{a.label}] skipped: {e}", file=sys.stderr)
    rows = sorted(index.values(), key=lambda r: (r["title"] or "").lower())
    stamp = datetime.now().isoformat(timespec="seconds")
    (OUT / "index.json").write_text(json.dumps({"synced": stamp, "notebooks": rows}, indent=2, ensure_ascii=False))
    print(f"{len(rows)} notebooks -> {OUT}", file=sys.stderr)


# --- create (enterprise API) --------------------------------------------------------------------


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


def web_account(email: str | None) -> Session:
    """The signed-in Chrome account `email` (any [[chrome]] profile), or the first profile's first account."""
    chrome = load()[0] or [Chrome()]
    for c in chrome if email else chrome[:1]:
        try:  # by switcher index, not email: the upload endpoint ignores an email authuser
            found = discover(c) if email else [Session(c.profile, "0").open()]
        except Exception as e:  # e.g. no such profile, Keychain refused
            print(f"[chrome {c.profile}] {e}", file=sys.stderr)
            continue
        if s := next((x for x in found if not email or x.email == email), None):
            return s
    raise RuntimeError(f"no Chrome profile is signed in to notebook.google.com{f' as {email}' if email else ''}")


def create(account: str | None, paths: list[str], title: str | None, focus: str | None, lang: str):
    """New notebook from `paths` -> (account label, notebook id, url). `account` is a Chrome account's
    email (consumer NotebookLM), else an [[enterprise]] email; None = the first Chrome account."""
    ent = next((x for x in load()[1] if account and x.email == account), None)
    try:  # an email signed in to Chrome creates on the web even when it is also an [[enterprise]] one
        s = web_account(account)
    except RuntimeError:
        if not ent:
            raise
        s = None
    tmp, names, local = Path(tempfile.mkdtemp(prefix="nblm-zotero-")), [], []
    zfiles = []
    for p in paths:
        if ref := zotero_ref(p):
            name, got = zotero_pdfs(*ref, tmp)
            names.append(name)
            zfiles += got
        else:
            local.append(p)
    files = zfiles + [
        f for f in collect(local) if f.suffix[1:].lower() in MIME or print(f"skip (unsupported): {f}", file=sys.stderr)
    ]
    if not files:
        raise RuntimeError("no supported files")
    if not title:
        p = Path(paths[0]).resolve()
        title = (
            names[0]
            if names and len(paths) == 1
            else (p.name if p.is_dir() else p.stem)
            if len(paths) == 1
            else f"nblm {datetime.now():%Y-%m-%d %H:%M}"
        )
    if s:
        try:
            nb = web_create(s, files, title, focus, lang)
        except (IndexError, TypeError, ValueError) as e:  # an RPC payload changed shape
            raise RuntimeError(f"{s.last}: unexpected response ({type(e).__name__}: {e})") from None
        ledger = OUT / "created.json"  # sync files only these in Zotero
        mine = json.loads(ledger.read_text()) if ledger.exists() else []
        ledger.write_text(json.dumps(sorted({*mine, nb}), indent=1))
        try:
            web_share(s, nb)
        except RuntimeError as e:  # the notebook stands; only its link stays private
            print(f"not shared: {e}", file=sys.stderr)
        return s.email, nb, f"{WEB}/notebook/{nb}"
    a = ent
    nb = api(a, "POST", a.base, {"title": title})["notebookId"]
    print(f"[{a.label}] notebook {nb} ({title})", file=sys.stderr)
    if a.share:
        share(a, nb)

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
            st = api(a, "GET", f"{a.base}/{nb}/sources/{sid}").get("settings", {}).get("status", "")
            if st == "SOURCE_STATUS_COMPLETE" or "FAIL" in st:
                if "FAIL" in st:
                    print(f"source {sid} failed: {st}", file=sys.stderr)
                break
            time.sleep(5)

    opts = {"languageCode": lang, **({"episodeFocus": focus} if focus else {})}
    ao = api(a, "POST", f"{a.base}/{nb}/audioOverviews", {"generationOptions": opts})
    print(f"audio overview: {ao.get('audioOverview', {}).get('status')}", file=sys.stderr)
    return a.label, nb, ent_url(a, nb)


PUBLISH = OUT / "publish.json"  # notebook ids `-p` publishes; nothing else is ever published


def published() -> list[str]:
    return json.loads(PUBLISH.read_text()) if PUBLISH.exists() else []


def roster_rows(toggle: str | None = None) -> str:
    """The roster's fzf rows; `toggle` first flips that notebook in publish.json (ctrl-s)."""
    pub = published()
    if toggle:
        pub = sorted(set(pub) ^ {toggle})
        PUBLISH.write_text(json.dumps(pub, indent=1) + "\n")
    rows = []
    for n in sorted(json.loads((OUT / "index.json").read_text())["notebooks"], key=lambda n: n["accounts"][0]):
        z = n.get("zotero", [])
        filed = "filed" if (OUT / n["id"] / "zotero.json").exists() else ("paper" if z else "")
        audio = str(OUT / n["audio"][0]) if n["audio"] else ""
        shown = f"{n['accounts'][0].split('@')[0][:12]:<12} {n['sources']:>3} src {len(n['audio']):>2} ♪  {filed:<5}  "
        shown += "pub  " if n["id"] in pub else "     "
        rows.append(
            "\t".join([n["url"], audio, " ".join(x["url"] for x in z), n["id"], shown + (n["title"] or "(untitled)")])
        )
    return "\n".join(rows)


def roster() -> None:
    """index.json in fzf, one aligned row per notebook with a preview (links + summary). enter opens the
    notebook, ctrl-p plays its first audio, ctrl-z opens its Zotero paper on zotero.org, ctrl-s toggles
    whether `-p` publishes it."""
    preview = (
        f"echo {{1}}; echo {{3}} | tr ' ' '\\n'; echo; "
        f'fold -s -w "$FZF_PREVIEW_COLUMNS" {shlex.quote(str(OUT))}/{{4}}/summary.txt 2>/dev/null'
    )
    fzf = ["fzf", "-d", "\t", "--with-nth", "5", "--tiebreak", "index", "--preview", preview]
    fzf += [
        "--preview-window",
        "down,40%,wrap",
        "--header",
        "account       sources audio  zotero  pub  title   ·  enter open · ^p play · ^z paper · ^s publish",
    ]
    fzf += ["--track", "--id-nth", "4"]  # keep the cursor on the toggled row across the reload
    fzf += ["--bind", "enter:execute-silent(open {1})"]
    fzf += ["--bind", "ctrl-p:execute-silent([ -n {2} ] && afplay {2} >/dev/null 2>&1 &)"]
    fzf += ["--bind", "ctrl-z:execute-silent([ -n {3} ] && open $(echo {3} | cut -d' ' -f1))"]
    me = shlex.join([sys.executable, str(Path(__file__).absolute())])
    fzf += ["--bind", f"ctrl-s:reload({me} --toggle-publish {{4}})"]
    subprocess.run(fzf, input=roster_rows(), text=True)


# --- publish: the notebooks in publish.json as an unlisted podcast ---------------------------------
# Page + feed go to <site>/podcast/ (a git checkout, pushed); audio and transcript PDFs to the bucket
# mirror <media>/podcast/<notebook>/, copied up with rclone. Only adds files, never deletes any.

EXT = re.compile(r"\.(pdf|md|epub|txt|docx?)$", re.I)
CSS = """body { margin: 0; background: var(--bg-app); color: var(--text-primary); font-family: var(--font-sans);
       font-size: 15px; line-height: 1.6; -webkit-font-smoothing: antialiased; }
main { max-width: 760px; margin: 0 auto; padding: 40px 16px 80px; }
a { color: inherit; text-decoration-color: var(--border-medium); text-underline-offset: 2px; }
a:hover { text-decoration-color: currentColor; }
.masthead { display: flex; align-items: baseline; flex-wrap: wrap; column-gap: 16px; margin: 0 0 18px; }
h1 { font-size: 34px; font-weight: 700; line-height: 1.15; letter-spacing: -0.03em; margin: 0; }
.since { color: var(--text-secondary); font-size: 17px; }
.masthead .feed { margin-left: auto; font-size: 12.5px; color: var(--text-muted); }
.rule { height: 1px; background: var(--text-primary); margin: 0 0 18px; }
.note { color: var(--text-muted); font-size: 12.5px; margin: 0 0 8px; }
article { padding: 28px 0; border-top: 1px solid var(--border-hairline); }
.note + article { border-top: 0; }
.meta { margin: 0; color: var(--text-muted); font-size: 11px; letter-spacing: 0.08em; text-transform: uppercase;
        font-variant-numeric: tabular-nums; }
h2 { font-size: 21px; font-weight: 600; line-height: 1.3; letter-spacing: -0.01em; margin: 4px 0 2px; }
.nb { margin: 0; color: var(--text-muted); font-size: 13px; }
audio { display: block; width: 100%; height: 40px; margin: 14px 0; }
.summary { margin: 0 0 10px; color: var(--text-secondary); }
h3 { font-size: 10.5px; font-weight: 500; letter-spacing: 0.1em; text-transform: uppercase; color: var(--text-muted);
     margin: 16px 0 4px; }
ol { margin: 0; padding-left: 1.4em; font-size: 13px; color: var(--text-secondary); }
li { margin: 3px 0; overflow-wrap: anywhere; }
li a { color: var(--text-muted); font-size: 12px; margin-left: 4px; }
.links { display: flex; flex-wrap: wrap; gap: 4px 18px; font-size: 12.5px; margin: 14px 0 0; }
.turn { display: grid; grid-template-columns: 1.4em 1fr; gap: 0 10px; margin: 0 0 12px; }
.who { font-size: 11.5px; font-weight: 600; color: var(--text-muted); padding-top: 3px; }
.turn p { margin: 0; }
"""


def norm(s: str) -> str:
    """Lowercase alphanumerics of a name, without extension or a browser's " (1)" copy suffix."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r" \(\d+\)$", "", EXT.sub("", s.lower())))


def zotero_library(group: str) -> tuple[dict, dict]:
    """(top item key -> data, normalized title or attachment filename -> top item key), read-only."""

    def every(path: str) -> list[dict]:
        out: list[dict] = []
        while page := zot("GET", f"/groups/{group}/{path}&limit=100&start={len(out)}"):
            out += page
        return out

    top = {i["key"]: i["data"] for i in every("items/top?")}
    by = {norm(d.get("title", "")): k for k, d in top.items()}
    for a in every("items?itemType=attachment"):
        if (d := a["data"]).get("parentItem") in top and d.get("filename"):
            by[norm(d["filename"])] = d["parentItem"]
    by.pop("", None)
    return top, by


def cite(d: dict) -> str:
    """Authors (Year). Title. Venue."""
    cs = [c for c in d.get("creators", []) if c.get("creatorType") == "author"] or d.get("creators", [])
    names = [c.get("lastName") or c.get("name", "") for c in cs]
    who = f"{names[0]} et al." if len(names) > 2 else " & ".join(names)
    year = m.group() if (m := re.search(r"\d{4}", d.get("date", ""))) else "n.d."
    fields = ("publicationTitle", "bookTitle", "proceedingsTitle", "websiteTitle", "publisher", "university")
    venue = next((d[f] for f in fields if d.get(f)), "")
    return " ".join(
        filter(None, [f"{who} ({year}).".strip(), d.get("title", "").rstrip(".") + ".", venue and venue + "."])
    )


def source(name: str, group: str | None, lib: tuple[dict, dict]) -> tuple[str, str]:
    """(citation, Zotero link) for a source in the group library, else (its cleaned name, its URL or '')."""
    top, by = lib
    title = m.group(1) if (m := re.match(r".+? - \d{4} - (.+)", name)) else ""  # Zotero's "Author - Year - Title"
    k = m.group(1) if (m := ZKEY.match(name)) else by.get(norm(name)) or by.get(norm(title))
    if group and k in top:
        return cite(top[k]), zotero_url(group, k)
    name = name.split(" -- ")[0]  # shadow-library names: "Title -- Authors -- ... -- isbn -- md5 -- archive"
    clean = EXT.sub("", re.sub(r"^#+\s*|\*", "", ZKEY.sub("", name))).replace("_", " ").strip()
    return clean, name if name.startswith("https://") else ""


def hms(s: int) -> str:
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60}:{s % 60:02}"


def episodes(group: str | None) -> list[dict]:
    index = {n["id"]: n for n in json.loads((OUT / "index.json").read_text())["notebooks"]}
    lib = zotero_library(group) if group and os.environ.get("ZOTERO_API_KEY") else ({}, {})
    eps = []
    for nb in published():
        if not (n := index.get(nb)):
            print(f"publish: {nb} is not in index.json, skipped", file=sys.stderr)
            continue
        d = OUT / nb
        raw = json.loads((d / "notebook.json").read_text())["raw"]
        arts = json.loads(f.read_text())["raw"] if (f := d / "artifacts.json").exists() else []
        arts = {a[0]: a for a in arts if isinstance(a, list) and a} if isinstance(arts, list) else {}
        summary = plain(f.read_text().strip()) if (f := d / "summary.txt").exists() else ""
        names = [
            s[1] for s in (raw[1] if isinstance(raw, list) and len(raw) > 1 else None) or [] if isinstance(s[1], str)
        ]
        sources = list(dict.fromkeys(source(s, group, lib) for s in names))
        for rel in n["audio"]:
            a = OUT / rel
            art = arts.get(a.stem, [])
            # web artifact: art[15] = [created s, ns], art[10] = [updated s, ns] (observed 2026-11-25)
            ts = next((art[i][0] for i in (15, 10) if len(art) > i and isinstance(art[i], list) and art[i]), None)
            info = subprocess.run(["afinfo", str(a)], capture_output=True, text=True).stdout
            dur = round(float(m.group(1))) if (m := re.search(r"estimated duration: ([\d.]+)", info)) else 0
            md = a.with_name(f"{a.stem}.transcript.md")
            eps.append(
                {
                    "nb": nb,
                    "notebook": n["title"] or "",
                    "audio": a,
                    "title": (art[1] if len(art) > 1 and art[1] else None) or n["title"] or a.stem,
                    "date": datetime.fromtimestamp(ts or a.stat().st_mtime, UTC),
                    "dur": dur,
                    "summary": summary,
                    "sources": sources,
                    "transcript": md if md.exists() else None,
                }
            )
    return sorted(eps, key=lambda e: e["date"], reverse=True)


def page(cfg: dict, title: str, body: str, up: str = "") -> str:
    """One page of the podcast; `up` is the path back to podcast/ (t/ pages: '../')."""
    e = html.escape
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta name="color-scheme" content="light dark">
<title>{e(title)}</title>
<link rel="icon" href="{up}../favicon.jpg">
<link rel="stylesheet" href="{up}../tokens.css">
<link rel="stylesheet" href="{up}podcast.css">
<link rel="alternate" type="application/rss+xml" title="{e(cfg["title"])}" href="{up}feed.xml">
{cfg.get("head", "")}
</head>
<body>
<main>
{body}
</main>
</body>
</html>
"""


def publish() -> None:
    """Render the notebooks in publish.json into <site>/podcast/ (page, feed, transcript pages), copy their
    audio and transcript PDFs to the bucket, and commit + push the site when the page changed."""
    f = Path(os.environ.get("NBLM_ACCOUNTS", HERE / "accounts.toml"))
    cfg = tomllib.loads(f.read_text()).get("publish") if f.exists() else None
    if not cfg:
        sys.exit("-p needs a [publish] table in accounts.toml (see accounts.example.toml)")
    site, media = Path(cfg["site"]).expanduser() / "podcast", Path(cfg["media"]).expanduser() / "podcast"
    url, cdn = cfg["url"].rstrip("/") + "/", cfg["cdn"].rstrip("/") + "/podcast/"
    eps = episodes(load()[2])
    (site / "t").mkdir(parents=True, exist_ok=True)
    e = html.escape
    arts, items = [], []
    for ep in eps:
        a, stem = ep["audio"], ep["audio"].stem
        (media / ep["nb"]).mkdir(parents=True, exist_ok=True)
        if not (dst := media / ep["nb"] / a.name).exists() or dst.stat().st_size != a.stat().st_size:
            shutil.copy2(a, dst)
        audio, size = f"{cdn}{ep['nb']}/{a.name}", a.stat().st_size
        links = [f'<a href="{audio}" download>Download {a.suffix[1:]} · {size / 1e6:.0f} MB</a>']
        if md := ep["transcript"]:
            pdf = transcript_pdf(md, ep["title"], "Transcript of an " + DISCLAIMER[0].lower() + DISCLAIMER[1:])
            shutil.copy2(pdf, media / ep["nb"] / f"{stem}.transcript.pdf")
            body = f"""<p class="note"><a href="../#{stem}">← All episodes</a></p>
<h1>{e(ep["title"])}</h1>
<div class="rule"></div>
<p class="note">Transcript of an {e(DISCLAIMER[0].lower() + DISCLAIMER[1:])} Machine transcription, speakers
labelled A and B. <a href="{cdn}{ep["nb"]}/{stem}.transcript.pdf">PDF</a></p>
<audio controls preload="none" src="{audio}"></audio>
""" + "\n".join(f'<div class="turn"><span class="who">{e(w)}</span><p>{e(t)}</p></div>' for w, t in turns(md))
            (site / "t" / f"{stem}.html").write_text(page(cfg, f"{ep['title']} · transcript", body, "../"))
            links += [
                f'<a href="t/{stem}.html">Transcript</a>',
                f'<a href="{cdn}{ep["nb"]}/{stem}.transcript.pdf">PDF</a>',
            ]
        srcs = "\n".join(
            f"<li>{e(c)}"
            + (f' <a href="{e(u)}">{"Zotero" if "zotero.org" in u else "link"}</a>' if u else "")
            + "</li>"
            for c, u in ep["sources"]
        )
        summary = "".join(f'<p class="summary">{e(p)}</p>' for p in ep["summary"].split("\n\n") if p.strip())
        n = len(ep["sources"])
        when = f'<time datetime="{ep["date"]:%Y-%m-%d}">{ep["date"]:%-d %b %Y}</time>'
        meta = f"{when} · {hms(ep['dur'])} · {n} source{'s' * (n != 1)}"
        nbline = f'<p class="nb">Notebook: {e(ep["notebook"])}</p>' if ep["notebook"] != ep["title"] else ""
        arts.append(
            f"""<article id="{stem}">
<p class="meta">{meta}</p>
<h2>{e(ep["title"])}</h2>
{nbline}
<audio controls preload="none" src="{audio}"></audio>
{summary}
<h3>Sources</h3>
<ol>
{srcs}
</ol>
<p class="links">{" ".join(links)}</p>
</article>"""
        )
        ctype = "audio/x-m4a" if a.suffix == ".m4a" else MIME.get(a.suffix[1:], "audio/mpeg")
        desc = summary + f"<p>Sources:</p><ol>{srcs}</ol><p>{e(DISCLAIMER)}</p>"
        items.append(
            f"""<item>
<title>{e(ep["title"])}</title>
<guid isPermaLink="false">{stem}</guid>
<link>{url}#{stem}</link>
<pubDate>{format_datetime(ep["date"])}</pubDate>
<enclosure url="{audio}" length="{size}" type="{ctype}"/>
<itunes:duration>{ep["dur"]}</itunes:duration>
<description>{e(desc)}</description>
</item>"""
        )
    t = sum(ep["dur"] for ep in eps)
    total = f"{t // 3600} h {t // 60 % 60} min"
    body = f"""<header class="masthead"><h1>{e(cfg["title"])}</h1>
<span class="since">{len(eps)} episodes · {total}</span><a class="feed" href="feed.xml">RSS feed</a></header>
<div class="rule"></div>
<p class="note">{e(DISCLAIMER)} Each episode is a NotebookLM conversation about the sources listed under it, with
NotebookLM's own summary; transcripts are machine transcriptions.</p>
""" + "\n".join(arts)
    (site / "podcast.css").write_text(CSS)
    (site / "index.html").write_text(page(cfg, cfg["title"], body))
    icon = urllib.parse.urljoin(url, "../favicon.jpg")
    built = format_datetime(eps[0]["date"]) if eps else ""
    (site / "feed.xml").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:atom="http://www.w3.org/2005/Atom">
<channel>
<title>{e(cfg["title"])}</title>
<link>{url}</link>
<atom:link href="{url}feed.xml" rel="self" type="application/rss+xml"/>
<description>{e(DISCLAIMER)}</description>
<language>en</language>
<lastBuildDate>{built}</lastBuildDate>
<image><url>{icon}</url><title>{e(cfg["title"])}</title><link>{url}</link></image>
<itunes:image href="{icon}"/>
<itunes:author>{e(cfg.get("author", ""))}</itunes:author>
<itunes:explicit>false</itunes:explicit>
<itunes:category text="Science"/>
<itunes:block>Yes</itunes:block>
{chr(10).join(items)}
</channel>
</rss>
""")
    subprocess.run(["rclone", "copy", str(media), cfg["remote"].rstrip("/") + "/podcast"], check=True)
    git = ["git", "-C", str(site.parent)]
    if subprocess.run([*git, "status", "--porcelain", "--", "podcast"], capture_output=True, text=True).stdout:
        subprocess.run([*git, "add", "--", "podcast"], check=True)
        subprocess.run(
            [*git, "commit", "-qm", f"chore(podcast): refresh {datetime.now():%Y-%m-%d}", "--", "podcast"], check=True
        )
        subprocess.run([*git, "push", "-q"], check=True)
        print(f"published {len(eps)} episodes: {url}", file=sys.stderr)
    else:
        print(f"unchanged ({len(eps)} episodes): {url}", file=sys.stderr)


def main() -> None:
    ap = argparse.ArgumentParser(prog="nblm", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", help="files, folders or Zotero links for a new notebook (none = sync only)")
    ap.add_argument("-t", "--title")
    ap.add_argument("-f", "--focus", help="audio overview episode focus")
    ap.add_argument("-l", "--lang", default="en")
    ap.add_argument(
        "-a",
        "--account",
        help="email that creates it: an [[enterprise]] account or a signed-in Chrome "
        "account (default: the first Chrome account, consumer NotebookLM)",
    )
    ap.add_argument("-q", "--queue", action="store_true", help="also create notebooks for Zotero items tagged nblm")
    ap.add_argument("-r", "--roster", action="store_true", help="browse the last sync's notebooks in fzf, no sync")
    ap.add_argument(
        "-p",
        "--publish",
        action="store_true",
        help="publish the notebooks in publish.json as an unlisted podcast, no sync",
    )
    ap.add_argument("--toggle-publish", metavar="ID", help=argparse.SUPPRESS)  # the roster's ctrl-s
    args = ap.parse_args()
    if args.toggle_publish:
        return print(roster_rows(args.toggle_publish))
    if args.roster:
        return roster()
    if args.publish:
        return publish()
    sync()
    if args.queue:
        if not (group := load()[2]):
            sys.exit("-q needs [zotero] group")
        queue(group, args.account, args.focus, args.lang)
    if args.paths:
        try:
            _, _, url = create(args.account, args.paths, args.title, args.focus, args.lang)
        except (RuntimeError, OSError, subprocess.CalledProcessError) as e:
            sys.exit(f"create failed: {e}")
        print(url)
        webbrowser.open(url)


if __name__ == "__main__":
    main()

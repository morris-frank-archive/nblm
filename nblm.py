#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["pycookiecheat"]
# ///
"""nblm: NotebookLM notebooks from every signed-in account in one place; create one from files.

  nblm                        the TUI (fzf), newest first: enter plays its audio in the default player
                              (several: pick one first), ^o opens it on the web, ^z opens its paper,
                              ^s marks it for the podcast and publishes in the background, ^v revoices
                              its audio in fresh voices (cappy speech revoice; edit
                              <audio>.revoiced.md to cut lines), ^e edits a published episode's
                              notes and tags (the site's podcast:note), ^n creates a notebook from a pasted
                              link, file or folder, ^t works the Zotero tag queue (nblm -q) in the
                              background, ^r syncs every account
  nblm PATH [PATH ...]        create a notebook from the files (a folder = all its files, a Zotero
                              collection or item link = its PDFs)
       [-t TITLE] [-f EPISODE_FOCUS] [-l LANG] [-a ACCOUNT]
  nblm -s                     sync every account's notebooks, no TUI
  nblm -q                     sync, then work the Zotero tag queue: each item (a paper, or one PDF
                              attachment) tagged `nblm` gets a notebook and becomes `nblm:pending`;
                              a later run files its audio back and tags it `nblm:done`; an account
                              at its daily audio limit passes the item to the next signed-in one
  nblm -b                     backfill: file the audio of every notebook whose sources are all papers
                              already in one Zotero library, and tag those papers `nblm:done`
  nblm -p                     publish the marked notebooks as episode files; the site builds the feed
  nblm --setup                write the config step by step (also offered when it is missing or broken)
  nblm --limits               each account's audio overviews in the last 24 h and, at its daily limit,
                              when it is expected back (an estimate: 24 h after the hit)

Config: ~/.local/share/nblm/config.toml ($NBLM_HOME overrides the folder):
  [[chrome]]      a Chrome profile; every Google account in its account switcher is synced from
                  notebook.google.com (consumer NotebookLM / Gemini Notebook) with its cookies; new
                  notebooks are created here (first account, or -a EMAIL) and shared by link
  [[enterprise]]  a gcloud account + project on the NotebookLM Enterprise API (v1alpha, Pre-GA);
                  creates the notebook when -a names its email
  [zotero]        the team Zotero group (key, or $ZOTERO_API_KEY): PATH may be a zotero.org / zotero://
                  collection or item link, and audio overviews are filed back as Audio Recordings;
                  personal = true also works the key owner's own library
  [publish]       page URL, bucket mirror, rclone remote and CDN of the podcast
Data: notebooks/<notebook-id>/ + index.json next to the config; nblm.log holds background runs.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HOME = Path(os.environ.get("NBLM_HOME", "~/.local/share/nblm")).expanduser()
CONFIG, OUT, LOG = HOME / "config.toml", HOME / "notebooks", HOME / "nblm.log"
CHROME_DIR = Path.home() / "Library/Application Support/Google/Chrome"
ME = [sys.executable, str(Path(__file__).resolve())]  # how the TUI calls back into nblm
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


def problem(cfg: dict) -> str:
    """Why the config cannot be used, or '' when it can."""
    if not cfg.get("chrome") and not cfg.get("enterprise"):
        return "no [[chrome]] profile and no [[enterprise]] account"
    profiles = [c.get("profile", "Default") for c in cfg.get("chrome", [])]
    if bad := [p for p in profiles if not (CHROME_DIR / p).is_dir()]:
        return f"no such Chrome profile: {', '.join(bad)}"
    if any(not e.get("project") for e in cfg.get("enterprise", [])):
        return "an [[enterprise]] account has no project"
    return ""


@cache
def config() -> dict:
    """config.toml, parsed; a missing or broken one starts the setup when a person is at the terminal."""
    try:
        cfg = tomllib.loads(CONFIG.read_text())
        why = problem(cfg)
    except FileNotFoundError:
        cfg, why = {}, f"no config at {CONFIG}"
    except (tomllib.TOMLDecodeError, TypeError, AttributeError) as e:
        cfg, why = {}, f"{CONFIG} does not parse: {e}"
    if not why:
        return cfg
    if not sys.stdin.isatty():
        sys.exit(f"nblm: {why}; run `nblm --setup`")
    print(f"nblm: {why}.", file=sys.stderr)
    return setup()


@cache
def load() -> tuple[list[Chrome], list[Enterprise], str | None]:
    """(chrome profiles, enterprise accounts, Zotero group id or None)."""
    cfg = config()
    chrome = [Chrome(**c) for c in cfg.get("chrome", [])]
    ent = [Enterprise(**{**e, "share": tuple(e.get("share", ()))}) for e in cfg.get("enterprise", [])]
    return chrome, ent, (str(g) if (g := cfg.get("zotero", {}).get("group")) else None)


def ask(q: str, default: str = "") -> str:
    try:
        return input(f"{q}{f' [{default}]' if default else ''}: ").strip() or default
    except (EOFError, KeyboardInterrupt):
        sys.exit("\nsetup stopped; nothing written")


def setup() -> dict:
    """Walk through every config entry, saying where each value comes from, and write config.toml."""
    print(f"\nSetting up {CONFIG}. Enter keeps the [default]; Ctrl-C stops without writing.\n")
    try:
        state = json.loads((CHROME_DIR / "Local State").read_text())["profile"]["info_cache"]
    except (OSError, KeyError, ValueError):
        state = {}
    q = json.dumps  # a TOML basic string is a JSON string
    lines = ["# nblm config; `nblm --setup` rewrites it.", ""]
    if state:
        print("1. Chrome profiles. Every Google account signed in to notebook.google.com in one is synced.")
        profs = sorted(state)
        for i, p in enumerate(profs, 1):
            print(f"   {i}. {p:<12} {state[p].get('name', '')}  {state[p].get('user_name', '')}")
        for n in re.findall(r"\d+", ask("   Profiles to sync (numbers, comma-separated)", "1")):
            if 0 < int(n) <= len(profs):
                lines += ["[[chrome]]", f"profile = {q(profs[int(n) - 1])}", "skip = []", ""]
    else:
        print(f"1. Chrome: no profiles under {CHROME_DIR}; install Chrome and sign in to notebook.google.com.")
    print("\n2. NotebookLM Enterprise (optional). Needs gcloud signed in as that account (`gcloud auth login`);")
    print("   the project number is on the Cloud console dashboard of the project that runs NotebookLM.")
    if email := ask("   Enterprise email (empty = skip)"):
        project, loc = ask("   Project number"), ask("   Location (global | us | eu)", "global")
        share = [s.strip() for s in ask("   Readers of notebooks filed in Zotero (emails, comma-separated)").split(",")]
        lines += ["[[enterprise]]", f"email = {q(email)}", f"project = {q(project)}", f"location = {q(loc)}"]
        lines += [f"share = {q([s for s in share if s])}", ""]
    print("\n3. Zotero group (optional). The id is the number in zotero.org/groups/<id>/...; the key comes from")
    print("   zotero.org/settings/keys, with write access to that group (empty: $ZOTERO_API_KEY is used).")
    if (group := ask("   Group id (empty = skip)")).isdigit():
        key = ask("   API key")
        lines += ["[zotero]", f"group = {group}", *([f"key = {q(key)}"] if key else []), ""]
    print("\n4. Podcast (optional, ^s in the TUI): a local mirror of a media bucket, its rclone remote, its public")
    print("   URL, and the URL of the page that renders its podcast/episodes.json.")
    if url := ask("   Podcast page URL (empty = skip)"):
        pub = {"url": url, "media": ask("   Local bucket mirror")}
        pub |= {
            "remote": ask("   rclone remote of the bucket (e.g. B2:media)"),
            "cdn": ask("   Public URL of the bucket"),
        }
        pub |= {"title": ask("   Podcast title", "Audio overviews"), "author": ask("   Author")}
        lines += ["[publish]", *(f"{k} = {q(v)}" for k, v in pub.items()), ""]
    cfg = tomllib.loads("\n".join(lines))
    if why := problem(cfg):
        sys.exit(f"not written: {why}")
    HOME.mkdir(parents=True, exist_ok=True)
    if CONFIG.exists():
        CONFIG.replace(CONFIG.with_suffix(".toml.bak"))
    CONFIG.write_text("\n".join(lines))
    CONFIG.chmod(0o600)  # may hold the Zotero key
    print(f"\nwrote {CONFIG}\n")
    return cfg


# --- web: notebook.google.com through Chrome's cookies -------------------------------------------
# The web UI's undocumented batchexecute RPCs (LabsTailwindOrchestrationService); can break without
# notice. Payload layouts below were observed on 2026-11-16 (bl boq_cloud-ml-notebooklm-ui-unified).


@cache
def cookies(profile: str, host: str) -> str:
    from pycookiecheat import chrome_cookies

    jar = CHROME_DIR / profile / "Cookies"
    return "; ".join(f"{k}={v}" for k, v in chrome_cookies(f"https://{host}/", cookie_file=str(jar)).items())


PER_ACCOUNT = 8  # notebooks synced at once per account
BACKOFF = (5, 10)  # seconds before each retry of a 429; Google News throttled 250/500 ms retries (mario #2022)
LOCK = threading.Lock()  # the sync index, shared by the account threads


class Throttled(Exception):
    """A 429 that outlasted the retries: the account stops for this sync instead of pressing on."""


class AudioLimit(RuntimeError):
    """The account's daily Audio Overview limit: the queue moves on to the next account."""


UI_ERRORS = {2: "daily Audio Overview limit"}  # UserDisplayableError codes, as the web app words them


LIMITS = HOME / "limits.json"  # per account: audio overviews started in the last DAY, last limit hit
DAY = timedelta(hours=24)  # assumed rolling window: Google does not say when the daily limit lifts


def note_audio(email: str, limited: bool = False) -> None:
    """Ledger an audio overview started on `email`, or its daily limit hit."""
    with LOCK:
        d = json.loads(LIMITS.read_text()) if LIMITS.exists() else {}
        a, now = d.setdefault(email, {}), datetime.now(UTC)
        a["started"] = [t for t in a.get("started", []) if now - datetime.fromisoformat(t) < DAY]
        if limited:
            a["limited"] = now.isoformat(timespec="seconds")
        else:
            a["started"].append(now.isoformat(timespec="seconds"))
        LIMITS.write_text(json.dumps(d, indent=1))


def free_at(a: dict) -> datetime | None:
    """When an account at its limit is expected to take audio again: DAY after the hit; None if not limited."""
    return datetime.fromisoformat(a["limited"]) + DAY if "limited" in a else None


def limits(now: datetime | None = None) -> list[str]:
    """One line per ledgered account: audio started in the last DAY, and its limit state."""
    now, d = now or datetime.now(UTC), json.loads(LIMITS.read_text()) if LIMITS.exists() else {}
    lines = []
    for email, a in sorted(d.items()):
        n = sum(now - datetime.fromisoformat(t) < DAY for t in a.get("started", []))
        free = free_at(a)
        state = (
            f"limit hit {(free - DAY).astimezone():%a %H:%M}, est. free {free.astimezone():%a %H:%M}"
            if free and free > now
            else "available"
        )
        lines.append(f"{email:32} {n:2} audio in 24 h   {state}")
    return lines


def rpc_error(rpcid: str, detail) -> RuntimeError:
    """The exception for a failed batchexecute call; detail is e[5]: [code, _, [[ErrorInfo type, [reason]]]]."""
    if m := re.search(r"UserDisplayableError', \[\[None, \[\[(\d+)\]\]", str(detail)):
        code = int(m[1])
        why = UI_ERRORS.get(code, f"UserDisplayableError {code}")
        return (AudioLimit if code == 2 else RuntimeError)(f"{rpcid}: {why}")
    why = re.findall(r"'([A-Z_]{4,})'", str(detail)) or [str(detail)[:200]]
    return RuntimeError(f"{rpcid}: {', '.join(why)}")


def patient(send):
    """send() again after each BACKOFF on a 429; Throttled once they run out."""
    for wait in (*BACKOFF, None):
        try:
            return send()
        except HTTPError as e:
            if e.code != 429:
                raise
            if wait is None:
                raise Throttled(f"429 from {urllib.parse.urlsplit(e.url).hostname}") from None
            time.sleep(wait)


def each(fn, items) -> None:
    """fn over items, PER_ACCOUNT at once; Throttled cancels the rest and propagates."""
    with ThreadPoolExecutor(PER_ACCOUNT) as ex:
        futures = [ex.submit(fn, i) for i in items]
        for f in futures:
            try:
                f.result()
            except Throttled:
                ex.shutdown(cancel_futures=True)
                raise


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
            req = Request(url, data=data, headers=h | (headers or {}))
            try:
                with patient(lambda req=req: _opener.open(req, timeout=300)) as r:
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
                if e[2] is None:
                    raise rpc_error(rpcid, e[5])
                return json.loads(e[2])
        raise RuntimeError(f"{rpcid}: unexpected response")


TOKENS = ("SNlM0e", "cfb2h", "FdrFJe", "oPEP7c")  # csrf, build label, session id, signed-in email
FORM = "application/x-www-form-urlencoded;charset=UTF-8"


def pname(profile: str) -> str:
    """The profile's name as Chrome's profile picker shows it, else its folder name."""
    try:
        return json.loads((CHROME_DIR / "Local State").read_text())["profile"]["info_cache"][profile]["name"]
    except (OSError, KeyError, ValueError):
        return profile


def discover(c: Chrome) -> list[Session]:
    """Every account in the profile's switcher: authuser 0, 1, ... until an index falls back to a
    seen account (Google serves authuser 0 for an unused index)."""
    found, seen = [], set()
    for i in range(MAX_AUTHUSER):
        try:
            s = Session(c.profile, str(i)).open()
        except RuntimeError as e:  # one signed-out account must not hide the ones after it
            print(f"[chrome {pname(c.profile)} #{i}] skipped: {e}", file=sys.stderr)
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
    # the original audio, not its transcript, revoicing or their PDFs
    if done := next(
        (
            p
            for p in d.glob(f"{art[0]}.*")
            if MIME.get(p.suffix[1:], "").startswith("audio/") and ".revoiced." not in p.name
        ),
        None,
    ):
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

    def one(n):  # n: [title, sources [[[id], name, meta, ...]], id, emoji, _, meta, ...]
        try:
            sync_web_one(s, n, index, mine)
        except Throttled:
            raise
        except Exception as e:
            print(f"  {n[0] if n else n}: {type(e).__name__}: {e}", file=sys.stderr)

    each(one, nbs)


def sync_web_one(s: Session, n: list, index: dict, mine: set) -> None:
    title, sources, nb = n[0], n[1] or [], n[2]
    with LOCK:  # claim it, so an account sharing it does not sync it too
        if nb in index:
            index[nb]["accounts"].append(s.email)
            return
        r = index[nb] = row(nb, title, s.email, "web", len(sources), [], f"{WEB}/notebook/{nb}?authuser={s.email}")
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
    r["audio"] = [str(p.relative_to(OUT)) for p in audio]
    print(f"  {title}{f'  [{len(audio)} audio]' if audio else ''}", file=sys.stderr)
    keys = sorted({m.group(1) for src in sources if isinstance(src[1], str) and (m := ZKEY.match(src[1]))})
    if load()[2] and keys:
        try:
            r["zotero"] = [{"key": k, "url": zotero_url(lib_of(k), k)} for k in keys]
            if audio and nb in mine:  # only notebooks nblm created (created.json); hand-made ones stay untouched
                try:  # link-public, so the URL filed in Zotero opens for the team
                    web_share(s, nb)
                except RuntimeError as e:  # e.g. a Workspace admin forbids link sharing
                    print(f"  {title}: not shared: {e}", file=sys.stderr)
                summary = f.read_text().strip() if (f := d / "summary.txt").exists() else ""
                names = {a[0]: a[1] for a in arts}
                for lib, ks in by_lib(keys).items():
                    writeback(lib, ks, audio, names, d, f"{WEB}/notebook/{nb}", "NotebookLM", summary)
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
    A Workspace whose admin forbids link sharing answers BLOCKED_BY_ADMIN_POLICY."""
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
    try:
        art = s.rpc("R7cb6c", [ctx, nb, [None, None, 1, [[[i]] for i in ids], None, None, [None, opts]]])
    except AudioLimit:  # delete it, or the retry on the next account leaves a duplicate without audio
        note_audio(s.email, limited=True)
        s.rpc("WWINqb", [[nb], [2]])
        print(f"[{s.email}] deleted notebook {nb}: daily Audio Overview limit", file=sys.stderr)
        raise
    note_audio(s.email)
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
        with patient(lambda: urlopen(Request(url, data=data, method=method, headers=h), timeout=120)) as r:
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

    def one(n):
        try:
            sync_enterprise_one(a, web, n, index)
        except Throttled:
            raise
        except Exception as e:
            print(f"  {n.get('notebookId')}: {type(e).__name__}: {e}", file=sys.stderr)

    each(one, nbs)


def sync_enterprise_one(a: Enterprise, web: Session | None, n: dict, index: dict) -> None:
    nb = n["notebookId"]
    with LOCK:  # claim it, so an account sharing it does not sync it too
        if nb in index:
            index[nb]["accounts"].append(a.label)
            return
        index[nb] = row(nb, n.get("title"), a.label, "enterprise", 0, [], ent_url(a, nb))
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
    r = index[nb]
    r |= {"title": title, "sources": len(body.get("sources", [])), "audio": [str(p.relative_to(OUT)) for p in audio]}
    print(f"  {title}{f'  [{len(audio)} audio]' if audio else ''}", file=sys.stderr)
    if load()[2]:
        keys = sorted({m.group(1) for src in body.get("sources", []) if (m := ZKEY.match(src.get("title", "")))})
        names = {art[0]: art[1] for art in arts}
        try:
            r["zotero"] = [{"key": k, "url": zotero_url(lib_of(k), k)} for k in keys]
            if keys and audio:
                share(a, nb)
                for lib, ks in by_lib(keys).items():
                    writeback(lib, ks, audio, names, d, r["url"], "NotebookLM Enterprise")
        except (RuntimeError, OSError) as e:
            print(f"  {title}: zotero: {e}", file=sys.stderr)


# --- zotero: the team group library ----------------------------------------------------------------
# Sources uploaded from Zotero are named "<item key> · <author year> · <title>.pdf", so a notebook's
# sources map back to Zotero items on every sync.

ZKEY = re.compile(r"^([A-Z0-9]{8})(?: · |  )")  # NotebookLM drops the "·" from upload names
ZAPI = "https://api.zotero.org"
DISCLAIMER = "AI-generated NotebookLM audio overview, not a publication."


def zkey() -> str | None:
    return config().get("zotero", {}).get("key") or os.environ.get("ZOTERO_API_KEY")


def zot(method: str, path: str, body=None, data: bytes | None = None, headers=None, raw=False):
    if not (key := zkey()):
        raise RuntimeError("no Zotero key: set [zotero] key in the config or $ZOTERO_API_KEY")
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


# A library is an API path: "/groups/<id>" (the team group) or "/users/<id>" (the key owner's own).


@cache
def me() -> dict:
    """The key owner: {"userID", "username", ...}."""
    return zot("GET", "/keys/current")


def libraries() -> list[str]:
    """The libraries the queue works: the group, then the key owner's own if `personal = true`."""
    libs = [f"/groups/{g}"] if (g := load()[2]) else []
    return libs + ([f"/users/{me()['userID']}"] if config().get("zotero", {}).get("personal") else [])


@cache
def zotero_slug(group: str) -> str:
    return re.sub(r"\W+", "_", zot("GET", f"/groups/{group}")["data"]["name"].strip().lower())


def zotero_url(lib: str, key: str) -> str:
    if lib.startswith("/users/"):
        return f"https://www.zotero.org/{me()['username']}/items/{key}/library"
    group = lib.rsplit("/", 1)[1]
    return f"https://www.zotero.org/groups/{group}/{zotero_slug(group)}/items/{key}/library"


def zotero_ref(arg: str) -> tuple[str, str, str] | None:
    """(library, 'collections'|'items', key) for a zotero.org or zotero://select link, else None. A link
    without groups/<id> (zotero.org/<username>/... or zotero://select/library/...) is the key owner's own."""
    if not ("zotero.org" in arg or arg.startswith("zotero://")):
        return None
    if m := re.search(r"groups/(\d+)/(?:[^/]+/)?(collections|items)/([A-Z0-9]{8})", arg):
        return f"/groups/{m[1]}", m[2], m[3]
    if m := re.search(r"(?:zotero\.org/[^/]+|select/library)/(collections|items)/([A-Z0-9]{8})", arg):
        return f"/users/{me()['userID']}", m[1], m[2]
    return None


LIBS = OUT / "libraries.json"  # item key -> library, for keys fetched from outside the group


def lib_of(key: str) -> str:
    """The library a notebook source came from: recorded by zotero_pdfs, else the group (older notebooks)."""
    return (json.loads(LIBS.read_text()) if LIBS.exists() else {}).get(key) or f"/groups/{load()[2]}"


def by_lib(keys: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k in keys:
        out.setdefault(lib_of(k), []).append(k)
    return out


def zotero_pdfs(lib: str, kind: str, key: str, into: Path) -> tuple[str, list[Path]]:
    """Download the main PDF of each item behind a collection or item link; returns (name, files)."""
    g = lib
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
        if g.startswith("/users/"):
            OUT.mkdir(parents=True, exist_ok=True)
            LIBS.write_text(json.dumps({**(json.loads(LIBS.read_text()) if LIBS.exists() else {}), d["key"]: g}))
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
        out = subprocess.run(["cappy", "recording", "transcribe", str(a)], capture_output=True, text=True)
        if out.returncode:  # cappy's stderr says why (exit 4: sign-in or config), the bare status does not
            raise RuntimeError(f"cappy transcribe exit {out.returncode}: {out.stderr.strip()[-300:]}")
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
    if not dst.exists() or dst.stat().st_mtime < md.stat().st_mtime:  # a .revoiced.md is edited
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
    lib: str, keys: list[str], audio: list[Path], names: dict, d: Path, nb_url: str, label: str, summary: str = ""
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
    g = lib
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


def queue(lib: str, accounts: list[str], focus: str | None, lang: str) -> None:
    """The Zotero tag queue: an item (paper or single attachment) tagged `nblm` gets a notebook and
    becomes `nblm:pending`; once the sync before this has filed its audio, it becomes `nblm:done`.
    queue.json maps item key -> notebook id. An account at its daily Audio Overview limit is dropped
    from `accounts` and the item goes to the next; with none left it waits for the next run."""
    g, state_f = lib, OUT / "queue.json"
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
                    nb = state.get(key)
                    while not nb and accounts:
                        try:
                            nb = create(accounts[0], [zotero_url(lib, key)], None, focus, lang)[1]
                        except AudioLimit:
                            print(f"queue: {accounts.pop(0)} at its daily Audio Overview limit", file=sys.stderr)
                    if not nb:
                        print(f"queue: {key} {title}: every account at its limit; next run", file=sys.stderr)
                        continue
                    state[key] = nb
                    state_f.write_text(json.dumps(state, indent=1))
                    idx = json.loads((f := OUT / "index.json").read_text())  # TUI shows it as a paper before the sync
                    for r in idx["notebooks"]:
                        if r["id"] == nb:
                            r["zotero"] = [{"key": key, "url": zotero_url(lib, key)}]
                    f.write_text(json.dumps(idx, indent=2, ensure_ascii=False))
                    retag(g, key, tag, "nblm:pending")
                    print(f"queue: {key} {title}: notebook {nb}", file=sys.stderr)
            except (Exception, SystemExit) as e:  # SystemExit: collect() on a missing path
                print(f"queue: {key} {title}: {type(e).__name__}: {e}", file=sys.stderr)


def mark_done(g: str, key: str) -> None:
    item = zot("GET", f"{g}/items/{key}")
    tags = [t for t in item["data"]["tags"] if t["tag"] not in ("nblm", "nblm:pending", "nblm:done")]
    hdr = {"If-Unmodified-Since-Version": str(item["version"])}
    zot("PATCH", f"{g}/items/{key}", {"tags": [*tags, {"tag": "nblm:done"}]}, headers=hdr, raw=True)


def backfill() -> None:
    """File the audio of notebooks made before the queue, or by hand. Only a notebook whose every source is
    a paper already in one library qualifies, so nothing else it was built from reaches Zotero. Remote
    notebooks stay untouched (not shared), so a filed URL opens only for those it was shared with."""
    libs = {lib: zotero_library(lib) for lib in libraries()}
    index = {n["id"]: n for n in json.loads((OUT / "index.json").read_text())["notebooks"]}
    for d in sorted(p for p in OUT.iterdir() if p.is_dir()):
        audio = sorted(  # zotero-*.m4a: compact()'s upload copy of a WAV, not its own overview
            p
            for p in d.iterdir()
            if MIME.get(p.suffix[1:], "").startswith("audio/") and not p.name.startswith("zotero-")
        )
        done = json.loads(f.read_text()) if (f := d / "zotero.json").exists() else {}
        if all(done.get(a.name, {}).get("complete") for a in audio) or not (f := d / "notebook.json").exists():
            continue
        j, n = json.loads(f.read_text()), index.get(d.name, {})
        if "raw" in j:  # web: raw[1] = [[id, name, ...], ...]
            raw = j["raw"]
            srcs = (raw[1] if isinstance(raw, list) and len(raw) > 1 else None) or []
            names = [s[1] for s in srcs if isinstance(s[1], str)]
        else:
            names = [s.get("title", "") for s in j.get("sources", [])]
        hits = {lib: [match(s, z) for s in names] for lib, z in libs.items()}
        lib = next((lib for lib, ks in hits.items() if names and all(ks)), None)
        if not lib:
            continue
        keys = sorted(set(hits[lib]))
        arts = json.loads(f.read_text())["raw"] if (f := d / "artifacts.json").exists() else []
        arts = {a[0]: a[1] for a in arts if isinstance(a, list) and len(a) > 1} if isinstance(arts, list) else {}
        summary = f.read_text().strip() if (f := d / "summary.txt").exists() else ""
        web = n.get("backend", "web") == "web"
        url = f"{WEB}/notebook/{d.name}" if web else n.get("url", "")
        try:
            writeback(lib, keys, audio, arts, d, url, "NotebookLM" if web else "NotebookLM Enterprise", summary)
            for k in keys:
                mark_done(lib, k)
            print(f"backfill: {n.get('title') or d.name}: {lib} {', '.join(keys)}", file=sys.stderr)
        except (RuntimeError, OSError, subprocess.CalledProcessError) as e:
            print(f"backfill: {n.get('title') or d.name}: {e}", file=sys.stderr)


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
    synced: set[tuple[str, str]] = (
        set()
    )  # (backend, account) whose listing worked: a web and an enterprise account can share an email
    chrome, ent, _ = load()
    jobs = [(("enterprise", a.label), sync_enterprise, a) for a in ent]
    for c in chrome:
        try:
            jobs += [(("web", s.email), sync_web, s) for s in discover(c)]
        except Exception as e:  # e.g. no such Chrome profile, Keychain access refused
            print(f"[chrome {pname(c.profile)}] skipped: {e}", file=sys.stderr)

    def account(job):
        name, fn, acc = job
        try:
            fn(acc, index)
            synced.add(name)
        except (RuntimeError, OSError, subprocess.CalledProcessError, Throttled) as e:
            print(f"[{name[1]}] skipped: {e}", file=sys.stderr)

    with ThreadPoolExecutor(max(len(jobs), 1)) as ex:  # accounts side by side, each PER_ACCOUNT wide
        list(ex.map(account, jobs))
    keep_unsynced(index, synced)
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


def keep_unsynced(index: dict, synced: set[tuple[str, str]]) -> None:
    """Carry over the last index's rows of accounts that did not sync this time (signed out, expired
    licence), so one failed account does not empty the TUI; a synced account's deleted notebooks drop."""
    old = json.loads(f.read_text())["notebooks"] if (f := OUT / "index.json").exists() else []
    for r in old:
        if r["id"] not in index and not synced & {(r["backend"], a) for a in r["accounts"]}:
            index[r["id"]] = r


def web_account(email: str | None) -> Session:
    """The signed-in Chrome account `email` (any [[chrome]] profile), or the first profile's first account."""
    chrome = load()[0] or [Chrome()]
    for c in chrome if email else chrome[:1]:
        try:  # by switcher index, not email: the upload endpoint ignores an email authuser
            found = discover(c) if email else [Session(c.profile, "0").open()]
        except Exception as e:  # e.g. no such profile, Keychain refused
            print(f"[chrome {pname(c.profile)}] {e}", file=sys.stderr)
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
        return listed(row(nb, title, s.email, "web", len(files), [], f"{WEB}/notebook/{nb}?authuser={s.email}"))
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
    return listed(row(nb, title, a.label, "enterprise", len(files), [], ent_url(a, nb)))


def listed(r: dict) -> tuple[str, str, str]:
    """Put a new notebook into index.json at once, so the TUI shows it before the next sync."""
    idx = json.loads(f.read_text()) if (f := OUT / "index.json").exists() else {"synced": "", "notebooks": []}
    r["created"] = time.time()
    idx["notebooks"] = [n for n in idx["notebooks"] if n["id"] != r["id"]] + [r]
    OUT.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(idx, indent=2, ensure_ascii=False))
    return r["accounts"][0], r["id"], r["url"]


PUBLISH = OUT / "publish.json"  # notebook ids `-p` publishes; nothing else is ever published


def published() -> list[str]:
    return json.loads(PUBLISH.read_text()) if PUBLISH.exists() else []


def notebooks() -> list[dict]:
    """index.json's notebooks, newest first, each with `created` (epoch s)."""
    out = []
    for n in json.loads(f.read_text())["notebooks"] if (f := OUT / "index.json").exists() else []:
        d = OUT / n["id"]
        if not n.get("created"):
            try:  # web raw[5][8] = [created s, ns] (observed 2026-11-27); enterprise metadata.createTime
                j = json.loads((d / "notebook.json").read_text())
                if "raw" in j:
                    n["created"] = j["raw"][5][8][0]
                elif ct := j.get("notebook", j).get("metadata", {}).get("createTime"):
                    n["created"] = datetime.fromisoformat(ct).timestamp()
            except (OSError, ValueError, LookupError, TypeError, AttributeError):
                pass
            n["created"] = n.get("created") or (d.stat().st_mtime if d.exists() else 0)
        out.append(n)
    return sorted(out, key=lambda n: n["created"], reverse=True)


def tui_rows() -> str:
    """One fzf row per notebook: hidden fields url, audio, paper urls, id; then what is shown."""
    pub, rows = published(), []
    for n in notebooks():
        z = n.get("zotero", [])
        # Zotero red #CC2936: ● audio filed back, ○ built from papers but nothing filed yet
        filed = (OUT / n["id"] / "zotero.json").exists()  # backfilled ones have no index link, only this
        zot = f"\033[38;2;204;41;54m{'●' if filed else '○'} zot\033[0m" if z or filed else "     "
        mark = "\033[38;2;238;128;42m\uf09e rss\033[0m" if n["id"] in pub else "     "  # feed-icon orange
        when = f"\033[2m{datetime.fromtimestamp(n['created']):%Y-%m-%d}\033[0m"
        shown = f"{when}  \uf0f6 {n['sources']:>3}  ♪ {len(n['audio']):>2}  {zot}  {mark}  {n['title'] or '(untitled)'}"
        audio = str(OUT / n["audio"][0]) if n["audio"] else ""
        rows.append("\t".join([n["url"], audio, " ".join(x["url"] for x in z), n["id"], shown]))
    return "\n".join(rows)


def preview(nb: str) -> None:
    """The TUI's preview pane: date, accounts, links, sources, summary."""
    n = next((x for x in notebooks() if x["id"] == nb), None)
    if not n:
        return
    d, b = OUT / nb, "\033[1m{}\033[0m".format
    print(b(n["title"] or "(untitled)"))
    pub = " · marked for the podcast" if nb in published() else ""
    print(f"{datetime.fromtimestamp(n['created']):%a %-d %b %Y, %H:%M} · {n['backend']}{pub}")
    print(f"{', '.join(n['accounts'])}\n{n['url']}")
    for z in n.get("zotero", []):
        print(z["url"])
    try:
        j = json.loads((d / "notebook.json").read_text())
        names = (
            [s[1] for s in j["raw"][1] or []]
            if "raw" in j
            else [s.get("title") for s in j.get("notebook", j).get("sources", [])]
        )
    except (OSError, ValueError, LookupError, TypeError):
        names = []
    if names:
        print(f"\n{b(f'Sources ({len(names)})')}")
        for s in names:
            print(f"  · {s}")
    if (f := d / "summary.txt").exists():
        print(f"\n{b('Summary')}\n{plain(f.read_text().strip())}")
    try:  # artifact id (the audio file's stem) -> its title
        titles = {a[0]: a[1] for a in json.loads((d / "artifacts.json").read_text())["raw"]}
    except (OSError, ValueError, LookupError, TypeError):
        titles = {}
    for rel in n["audio"]:
        a = OUT / rel
        print(f"\n{b(titles.get(a.stem) or a.stem)}\n{a}")
        if (r := a.with_name(f"{a.stem}.revoiced.mp3")).exists():  # ^v's, beside its editable .revoiced.md
            print(r)
        if (t := a.with_name(f"{a.stem}.transcript.md")).exists():
            print(t)
            for who, line in turns(t):
                print(f"{who}: {line}")


def play(nb: str) -> None:
    """enter: open the notebook's audio in the default player; with several (revoicings count), pick one in fzf."""
    n = next((x for x in notebooks() if x["id"] == nb), None)
    try:
        titles = {a[0]: a[1] for a in json.loads((OUT / nb / "artifacts.json").read_text())["raw"]}
    except (OSError, ValueError, LookupError, TypeError):
        titles = {}
    opts = []
    for rel in n["audio"] if n else []:
        a = OUT / rel
        opts.append((a, titles.get(a.stem) or a.stem))
        if (v := a.with_name(f"{a.stem}.revoiced.mp3")).exists():
            opts.append((v, f"{titles.get(a.stem) or a.stem} (revoiced)"))
    if len(opts) > 1:
        rows = "\n".join(f"{a}\t{t}" for a, t in opts)
        pick = ["fzf", "-d", "\t", "--with-nth", "2", "--header", "enter play · esc back"]
        out = subprocess.run(pick, input=rows, text=True, stdout=subprocess.PIPE).stdout
        opts = [(Path(out.split("\t")[0]), "")] if out.strip() else []
    if opts:
        subprocess.run(["open", str(opts[0][0])])


def revoice(nb: str) -> None:
    """^v: the notebook's first audio overview spoken again by cappy in a fresh cast of voices.
    It speaks <stem>.revoiced.md, a copy of the transcript made once, so a line edited out there
    stays out of every later revoicing, and a `voices:` block in its front matter (speaker: Fish voice id)
    pins those speakers instead of drawing them; cappy writes <stem>.revoiced.mp3 beside it."""
    n = next((x for x in notebooks() if x["id"] == nb), None)
    if not n or not n["audio"]:
        sys.exit("revoice: this notebook has no audio overview")
    a = OUT / n["audio"][0]
    if not (md := a.with_name(f"{a.stem}.revoiced.md")).exists():
        shutil.copy2(transcript(a), md)
    subprocess.run(["cappy", "speech", "revoice", str(md)], check=True)
    if nb in published():  # a podcast episode takes its revoicing at once
        publish()


def mark(nb: str) -> None:
    """^s: flip `nb` in publish.json and publish in the background."""
    PUBLISH.write_text(json.dumps(sorted(set(published()) ^ {nb}), indent=1) + "\n")
    background("-p")


def note(nb: str) -> None:
    """^e: edit the published episode's notes and tags with the site's podcast:note, which rebuilds the feed."""
    cfg = config().get("publish") or {}
    eps = sorted((Path(cfg.get("media", "/nonexistent")).expanduser() / "podcast" / nb).glob("*.episode.json"))
    if not eps:
        input("not published yet: ^s first. [enter]")
        return
    stem = eps[0].name.removesuffix(".episode.json")
    subprocess.run(["mise", "run", "podcast:note", stem], cwd=Path(cfg["site"]).expanduser())


def background(*args: str) -> None:
    """Run nblm with `args` detached from the TUI, output appended to nblm.log."""
    with LOG.open("a") as log:
        log.write(f"\n--- {datetime.now():%Y-%m-%d %H:%M:%S} nblm {shlex.join(args)}\n")
        log.flush()
        subprocess.Popen([*ME, *args], stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)


def new() -> None:
    """^n: read a pasted Zotero link, file or folder (several: space-separated) and create in the background."""
    print("\nNew notebook: paste a Zotero link, a file or a folder (several: space-separated; empty cancels).")
    while True:
        try:
            line = input("› ").strip()
            paths = [p if zotero_ref(p) else str(Path(p).expanduser()) for p in shlex.split(line)]
        except (EOFError, KeyboardInterrupt):
            return
        except ValueError as e:  # unbalanced quotes
            print(f"  {e}")
            continue
        if not paths:
            return
        if bad := [p for p in paths if not zotero_ref(p) and not Path(p).exists()]:
            print(f"  not a Zotero link or an existing path: {', '.join(bad)}")
            continue
        title = input("Title (empty = from the source): ").strip()
        background(*paths, *(["-t", title] if title else []))
        print(f"creating in the background; progress in {LOG}")
        time.sleep(1)
        return


def tui() -> None:
    """index.json in fzf, newest first, with a preview of each notebook."""
    me = shlex.join(ME)
    synced = (
        json.loads(f.read_text()).get("synced", "")[:16].replace("T", " ") if (f := OUT / "index.json").exists() else ""
    )
    head = "enter play · ^o web · ^z paper · ^s podcast · ^e notes · ^v revoice · ^n new · ^t queue"
    head += f" · ^r sync (last {synced or 'never'}) · log {LOG}"
    fzf = ["fzf", "--ansi", "-d", "\t", "--with-nth", "5", "--tiebreak", "index", "--header", head]
    fzf += ["--preview", f"{me} --preview {{4}}", "--preview-window", "right,50%,wrap,<120(up,70%,wrap)"]
    fzf += ["--track", "--id-nth", "4"]  # keep the cursor on its notebook across reloads
    fzf += ["--bind", f"enter:execute({me} --play {{4}})"]
    fzf += ["--bind", "ctrl-o:execute-silent(open {1})"]
    fzf += ["--bind", "ctrl-z:execute-silent([ -n {3} ] && open $(echo {3} | cut -d' ' -f1))"]
    fzf += ["--bind", f"ctrl-s:execute-silent({me} --mark {{4}})+reload({me} --rows)+refresh-preview"]
    fzf += ["--bind", f"ctrl-e:execute({me} --note {{4}})"]
    fzf += ["--bind", f"ctrl-v:execute-silent({me} --revoice {{4}} >>{shlex.quote(str(LOG))} 2>&1 &)"]
    fzf += ["--bind", f"ctrl-t:execute-silent({me} -q >>{shlex.quote(str(LOG))} 2>&1 &)"]  # Zotero tag queue
    fzf += ["--bind", f"ctrl-n:execute({me} --new)+reload({me} --rows)"]
    fzf += ["--bind", f"ctrl-r:reload({me} -s 2>>{shlex.quote(str(LOG))}; {me} --rows)"]
    subprocess.run(fzf, input=tui_rows(), text=True)


# --- publish: the notebooks in publish.json as episode files ---------------------------------------
# Audio, transcript JSON/PDF/Markdown and one <stem>.episode.json per episode go to the bucket mirror
# <media>/podcast/<notebook>/; the site's `mise run podcast:build` turns every episode file into
# episodes.json + feed.xml and copies the mirror up with rclone (adds and updates, never deletes).

EXT = re.compile(r"\.(pdf|md|epub|txt|docx?)$", re.I)


def norm(s: str) -> str:
    """Lowercase alphanumerics of a name, without extension or a browser's " (1)" copy suffix."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r" \(\d+\)$", "", EXT.sub("", s.lower())))


def zotero_library(lib: str) -> tuple[dict, dict]:
    """(top item key -> data, normalized title or attachment filename -> top item key), read-only."""

    def every(path: str) -> list[dict]:
        out: list[dict] = []
        while page := zot("GET", f"{lib}/{path}&limit=100&start={len(out)}"):
            out += page
        return out

    top = {i["key"]: i["data"] for i in every("items/top?") if i["data"]["itemType"] != "audioRecording"}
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


def match(name: str, lib: tuple[dict, dict]) -> str | None:
    """The top item a notebook source was made from: its key prefix, title or attachment filename."""
    top, by = lib
    title = m.group(1) if (m := re.match(r".+? - \d{4} - (.+)", name)) else ""  # Zotero's "Author - Year - Title"
    k = m.group(1) if (m := ZKEY.match(name)) else by.get(norm(name)) or by.get(norm(title))
    return k if k in top else None


def paper_title(names: list[str], lib: tuple[dict, dict]) -> str | None:
    """The Zotero title of the paper a one-source notebook was made from."""
    k = match(names[0], lib) if len(names) == 1 else None
    return lib[0][k].get("title") or None if k else None


def source(name: str, group: str | None, libs: dict[str, tuple[dict, dict]]) -> tuple[str, str]:
    """(citation, DOI or group Zotero link) for a source in any library, else (its cleaned name, its URL or '')."""
    for lib, top_by in libs.items():
        if k := match(name, top_by):
            d = top_by[0][k]
            m = re.search(r"^DOI:\s*(\S+)", d.get("extra", ""), re.M | re.I)
            doi = d.get("DOI") or (m.group(1) if m else "")
            # a personal item's Zotero link is private, a DOI is not
            url = f"https://doi.org/{doi}" if doi else zotero_url(lib, k) if lib == f"/groups/{group}" else ""
            return cite(d), url
    name = name.split(" -- ")[0]  # shadow-library names: "Title -- Authors -- ... -- isbn -- md5 -- archive"
    clean = EXT.sub("", re.sub(r"^#+\s*|\*", "", ZKEY.sub("", name))).replace("_", " ").strip()
    return clean, name if name.startswith("https://") else ""


def episodes(group: str | None) -> list[dict]:
    index = {n["id"]: n for n in json.loads((OUT / "index.json").read_text())["notebooks"]}
    libs = {lib: zotero_library(lib) for lib in libraries()} if zkey() else {}
    eps = []
    for nb in published():
        d = OUT / nb
        if not (n := index.get(nb)) and not (d / "notebook.json").exists():
            print(f"publish: {nb} is not in index.json or on disk, skipped", file=sys.stderr)
            continue
        raw = json.loads((d / "notebook.json").read_text())["raw"]
        # an account the last sync skipped (e.g. expired licence) drops out of index.json; its folder still has it all
        n = n or {
            "title": raw[0] if raw and isinstance(raw[0], str) else "",
            "audio": [f"{nb}/{p.name}" for p in sorted(d.iterdir()) if MIME.get(p.suffix[1:], "").startswith("audio/")],
        }
        arts = json.loads(f.read_text())["raw"] if (f := d / "artifacts.json").exists() else []
        arts = {a[0]: a for a in arts if isinstance(a, list) and a} if isinstance(arts, list) else {}
        summary = plain(f.read_text().strip()) if (f := d / "summary.txt").exists() else ""
        names = [
            s[1] for s in (raw[1] if isinstance(raw, list) and len(raw) > 1 else None) or [] if isinstance(s[1], str)
        ]
        sources = list(dict.fromkeys(source(s, group, libs) for s in names))
        paper = next(filter(None, (paper_title(names, x) for x in libs.values())), None)
        for rel in n["audio"]:
            if rel.endswith(".revoiced.mp3") or "/zotero-" in rel:  # a revoicing or upload copy beside its original
                continue
            a = OUT / rel
            if (v := a.with_name(f"{a.stem}.revoiced.mp3")).exists():  # ^v's revoicing replaces it, under its id
                a, md = v, v.with_suffix(".md")
            else:
                md = transcript(a)  # transcribes one never filed to Zotero
            stem = a.stem.removesuffix(".revoiced")
            art = arts.get(stem, [])
            # web artifact: art[15] = [created s, ns], art[10] = [updated s, ns] (observed 2026-11-25)
            ts = next((art[i][0] for i in (15, 10) if len(art) > i and isinstance(art[i], list) and art[i]), None)
            info = subprocess.run(["afinfo", str(a)], capture_output=True, text=True).stdout
            dur = round(float(m.group(1))) if (m := re.search(r"estimated duration: ([\d.]+)", info)) else 0
            eps.append(
                {
                    "nb": nb,
                    "id": stem,
                    "notebook": n["title"] or "",
                    "audio": a,
                    "title": paper or (art[1] if len(art) > 1 and art[1] else None) or n["title"] or stem,
                    "date": datetime.fromtimestamp(ts or a.stat().st_mtime, UTC),
                    "dur": dur,
                    "summary": summary,
                    "sources": sources,
                    "transcript": md,
                }
            )
    return sorted(eps, key=lambda e: e["date"], reverse=True)


def publish() -> None:
    """Write an episode file (<stem>.episode.json) next to each marked notebook's audio and transcripts in the
    bucket mirror, drop those of unmarked notebooks, and let the site build the feed from them."""
    if not (cfg := config().get("publish")):
        sys.exit(f"publishing needs a [publish] table in {CONFIG} (nblm --setup)")
    lock = (HOME / "publish.lock").open("w")  # ^s in the TUI can start several runs: one at a time, in order
    fcntl.flock(lock, fcntl.LOCK_EX)
    media = Path(cfg["media"]).expanduser() / "podcast"
    cdn = cfg["cdn"].rstrip("/") + "/podcast/"
    eps = episodes(load()[2])
    keep = set()
    for ep in eps:
        a, stem, nb = ep["audio"], ep["id"], ep["nb"]
        (media / nb).mkdir(parents=True, exist_ok=True)
        if not (dst := media / nb / a.name).exists() or dst.stat().st_size != a.stat().st_size:
            shutil.copy2(a, dst)
        size = a.stat().st_size
        audio = {
            "url": f"{cdn}{nb}/{a.name}",
            "size": size,
            "type": "audio/x-m4a" if a.suffix == ".m4a" else MIME.get(a.suffix[1:], "audio/mpeg"),
        }
        tr = None
        if md := ep["transcript"]:
            pdf = transcript_pdf(md, ep["title"], "Transcript of an " + DISCLAIMER[0].lower() + DISCLAIMER[1:])
            shutil.copy2(pdf, media / nb / f"{stem}.transcript.pdf")
            shutil.copy2(md, media / nb / f"{stem}.transcript.md")
            ts = [{"speaker": w, "text": t} for w, t in turns(md)]
            (media / nb / f"{stem}.transcript.json").write_text(json.dumps({"id": stem, "turns": ts}, indent=1))
            tr = {k: f"{cdn}{nb}/{stem}.transcript.{k}" for k in ("json", "pdf", "md")}
        f = media / nb / f"{stem}.episode.json"
        keep.add(f)
        out = {
            "id": stem,
            "kind": "notebooklm",
            "notebook": {"id": nb, "title": ep["notebook"]},
            "title": ep["title"],
            "date": ep["date"].isoformat(timespec="seconds"),
            "duration": ep["dur"],
            "audio": audio,
            "summary": [p.strip() for p in ep["summary"].split("\n\n") if p.strip()],
            "sources": [{"citation": c, "url": u or None} for c, u in ep["sources"]],
            "transcript": tr,
        }
        f.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    for f in media.glob("*/*.episode.json"):  # an unmarked notebook leaves the feed; other producers' files stay
        if f not in keep and json.loads(f.read_text()).get("kind") == "notebooklm":
            f.unlink()
    subprocess.run(["mise", "run", "podcast:build"], cwd=Path(cfg["site"]).expanduser(), check=True)
    print(f"published {len(eps)} NotebookLM episodes", file=sys.stderr)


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
    ap.add_argument("-s", "--sync", action="store_true", help="sync every account, no TUI")
    ap.add_argument(
        "-q", "--queue", action="store_true", help="sync, then create notebooks for Zotero items tagged nblm"
    )
    ap.add_argument("-b", "--backfill", action="store_true", help="file audio of notebooks built from Zotero papers")
    ap.add_argument("-p", "--publish", action="store_true", help="publish the marked notebooks as an unlisted podcast")
    ap.add_argument("--setup", action="store_true", help="write the config step by step")
    ap.add_argument("--limits", action="store_true", help="each account's audio in the last 24 h and limit state")
    for hidden in ("--rows", "--new"):  # the TUI's own calls
        ap.add_argument(hidden, action="store_true", help=argparse.SUPPRESS)
    for hidden in ("--preview", "--mark", "--revoice", "--play", "--note"):
        ap.add_argument(hidden, metavar="ID", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.rows:
        return print(tui_rows())
    if args.preview:
        return preview(args.preview)
    if args.mark:
        return mark(args.mark)
    if args.revoice:
        return revoice(args.revoice)
    if args.play:
        return play(args.play)
    if args.note:
        return note(args.note)
    if args.new:
        return new()
    if args.setup:
        setup()
        return
    if args.limits:
        return print("\n".join(limits()) or "no audio ledgered yet")
    if args.publish:
        return publish()
    if args.backfill:
        return backfill()
    if args.paths:
        try:
            _, _, url = create(args.account, args.paths, args.title, args.focus, args.lang)
        except (RuntimeError, OSError, subprocess.CalledProcessError) as e:
            sys.exit(f"create failed: {e}")
        print(url)
        return webbrowser.open(url)
    if args.sync or args.queue or not (OUT / "index.json").exists():
        sync()
    if args.queue:
        if not load()[2]:
            sys.exit("-q needs [zotero] group")
        accounts = [args.account] if args.account else [s.email for c in load()[0] for s in discover(c)]
        led = json.loads(LIMITS.read_text()) if LIMITS.exists() and not args.account else {}
        resting = [a for a in accounts if (f := free_at(led.get(a, {}))) and f > datetime.now(UTC)]
        accounts = [a for a in accounts if a not in resting]
        if resting:
            print(f"queue: at the daily audio limit, skipped: {', '.join(resting)}", file=sys.stderr)
        for lib in libraries():
            queue(lib, accounts, args.focus, args.lang)
    if not (args.sync or args.queue):
        config()  # a broken config is set up before the TUI, not inside a background ^r
        tui()


if __name__ == "__main__":
    main()

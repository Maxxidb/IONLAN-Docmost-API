#!/usr/bin/env python3
"""Put a Markdown file in Docmost as a page people edit there, and get their edits back.

Uses the REST API the Docmost web app itself uses (self-hosted, free edition, tested against v0.98): sign in with a
normal Docmost account, then create / replace / read pages in Markdown. Python 3.8+, standard library only.

    python3 docmost_sync.py spaces                         # the spaces you can use (name, slug)
    python3 docmost_sync.py push IONLAN-IPs-and-ports.md   # file -> Docmost page (made the first time, replaced after)
    python3 docmost_sync.py pull IONLAN-IPs-and-ports.md   # Docmost page -> file (the edits made in Docmost)
    python3 docmost_sync.py url  IONLAN-IPs-and-ports.md   # the page's link
    python3 docmost_sync.py check IONLAN-IPs-and-ports.md  # edited in Docmost since we last looked? -> Mattermost

Mattermost: with a Mattermost incoming webhook set (mattermost_url), every push that changes the page posts a message
(the page link, who, the changed lines), and `check` posts every edit made in Docmost itself, once. Docmost (free
edition) sends no webhooks of its own, so run `check` from cron, e.g. every 5 minutes:
    */5 * * * *  cd /opt/docmost-sync && python3 docmost_sync.py check /srv/docs/*.md

Settings: docmost_sync.ini next to this script (see below), or the environment variables DOCMOST_URL, DOCMOST_EMAIL,
DOCMOST_PASSWORD (or DOCMOST_PASSWORD_FILE), DOCMOST_SPACE, DOCMOST_MATTERMOST_URL; command-line options win.

    [docmost]
    url = http://docmost.example:3000
    email = bot@example.org          ; a Docmost user without two-factor login, member of the space (can edit)
    password_file = ~/.docmost-pw    ; or: password = ...
    space = network                  ; the space's slug or name
    verify_tls = true                ; false for a self-signed certificate
    mattermost_url = https://chat.example.org/hooks/xxxxxxxx   ; incoming webhook (empty = no messages)
    mattermost_channel =             ; optional: another channel than the webhook's own
    mattermost_username = Docmost    ; the name the messages show

The page title is the file's first "# " heading (it is not repeated in the page body); pull puts it back.
Which file is which page is kept in .docmost-pages.json next to the file.

Nobody's work is overwritten without asking: push stops when the page was edited in Docmost since the last push/pull
(pull first, or --force), and pull stops when the file has changes that were not pushed yet (push first, or --force).
"""
import argparse
import configparser
import difflib
import getpass
import hashlib
import json
import os
import re
import socket
import ssl
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_NAME = ".docmost-pages.json"


class DocmostError(Exception):
    pass


# ------------------------------------------------------------------ settings
def settings(args):
    ini = configparser.ConfigParser(inline_comment_prefixes=(";",), interpolation=None)   # "value   ; comment"
    ini.read(args.config or os.path.join(HERE, "docmost_sync.ini"), encoding="utf-8")
    sec = ini["docmost"] if ini.has_section("docmost") else {}

    def pick(name, opt=None):
        return opt or os.environ.get("DOCMOST_" + name.upper()) or sec.get(name, "")

    s = {"url": pick("url", args.url).rstrip("/"), "email": pick("email", args.email),
         "password": pick("password"), "space": pick("space", args.space),
         "verify_tls": str(sec.get("verify_tls", "true")).lower() not in ("false", "no", "0", "off"),
         "mattermost_url": "" if args.no_notify else pick("mattermost_url"),
         "mattermost_channel": pick("mattermost_channel"),
         "mattermost_username": pick("mattermost_username") or "Docmost",
         "by": args.by or os.environ.get("DOCMOST_BY") or f"{getpass.getuser()}@{socket.gethostname()}"}
    pw_file = pick("password_file")
    if not s["password"] and pw_file:
        with open(os.path.expanduser(pw_file), encoding="utf-8") as f:
            s["password"] = f.read().strip()
    if args.insecure:
        s["verify_tls"] = False
    missing = [k for k in ("url", "email", "password") if not s[k]]
    if missing:
        raise DocmostError("missing setting(s): " + ", ".join(missing) + " (docmost_sync.ini or DOCMOST_* variables)")
    return s


# ------------------------------------------------------------------ the API
class Docmost:
    def __init__(self, url, email, password, verify_tls=True):
        self.url, self.token = url, None
        self.ctx = None if verify_tls else ssl._create_unverified_context()
        self._login(email, password)

    def _send(self, path, body):
        req = urllib.request.Request(self.url + "/api" + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json"})
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            return urllib.request.urlopen(req, timeout=60, context=self.ctx)
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read().decode() or "{}").get("message") or e.reason
            except ValueError:
                msg = e.reason
            if isinstance(msg, list):
                msg = "; ".join(map(str, msg))
            raise DocmostError(f"{path}: HTTP {e.code}: {msg}") from None
        except urllib.error.URLError as e:
            raise DocmostError(f"cannot reach {self.url}: {e.reason}") from None

    def call(self, path, body):
        with self._send(path, body) as r:
            raw = r.read().decode() or "{}"
        out = json.loads(raw)
        return out.get("data", out) if isinstance(out, dict) else out

    def _login(self, email, password):
        with self._send("/auth/login", {"email": email, "password": password}) as r:
            cookies = r.headers.get_all("Set-Cookie") or []
            data = (json.loads(r.read().decode() or "{}") or {}).get("data") or {}
        if data.get("userHasMfa") or data.get("requiresMfaSetup"):
            raise DocmostError("this account uses two-factor login: use an account without it for the script")
        for c in cookies:
            m = re.match(r"\s*authToken=([^;]+)", c)
            if m:
                self.token = m.group(1)
                return
        raise DocmostError("signed in, but Docmost sent no authToken cookie (wrong URL?)")

    def spaces(self):
        return self._all("/spaces", {})

    def _all(self, path, body):
        """Every item of a paginated list."""
        items, cursor = [], None
        while True:
            page = self.call(path, dict(body, limit=100, **({"cursor": cursor} if cursor else {})))
            items += page.get("items", [])
            meta = page.get("meta") or {}
            cursor = meta.get("nextCursor")
            if not meta.get("hasNextPage") or not cursor:
                return items

    def space(self, want):
        if not want:
            raise DocmostError("which space? --space, or space = ... in docmost_sync.ini (see: spaces)")
        for s in self.spaces():
            if want in (s.get("slug"), s.get("name"), s.get("id")):
                return s
        raise DocmostError(f"no space {want!r} (or this account is not a member); see: spaces")

    def page(self, page_id):
        """The page with its content as Markdown, or None when it is gone."""
        try:
            p = self.call("/pages/info", {"pageId": page_id, "format": "markdown"})
        except DocmostError as e:
            if "HTTP 404" in str(e) or "HTTP 403" in str(e):
                return None
            raise
        return None if p.get("deletedAt") else p

    def root_page(self, space_id, title):
        for p in self._all("/pages/sidebar-pages", {"spaceId": space_id}):
            if (p.get("title") or "").strip() == title:
                return p
        return None

    def create(self, space_id, title, markdown, parent=None):
        body = {"spaceId": space_id, "title": title, "content": markdown, "format": "markdown"}
        if parent:
            body["parentPageId"] = parent
        return self.call("/pages/create", body)

    def replace(self, page_id, title, markdown):
        return self.call("/pages/update", {"pageId": page_id, "title": title, "content": markdown,
                                           "format": "markdown", "operation": "replace"})


# ------------------------------------------------------------------ Mattermost
def changes(old, new, limit=20):
    """The changed lines of old -> new: (added, removed, the first `limit` as +/- lines, how many more)."""
    lines = [ln for ln in difflib.unified_diff((old or "").strip().splitlines(), (new or "").strip().splitlines(),
                                               n=0, lineterm="")
             if ln[:1] in "+-" and not ln.startswith(("+++", "---")) and ln[1:].strip()]   # blank lines: no news
    added = sum(1 for ln in lines if ln.startswith("+"))
    return added, len(lines) - added, lines[:limit], max(0, len(lines) - limit)


def change_message(icon, title, url, what, old, new):
    added, removed, shown, more = changes(old, new)
    text = f"{icon} **[{title}]({url})** {what} (+{added} / -{removed} lines)"
    if shown:                                     # ``` in a line would end the code block
        text += "\n```diff\n" + "\n".join(ln[:200].replace("```", "'''") for ln in shown)
        text += (f"\n… and {more} more changed lines" if more else "") + "\n```"
    return text


def notify(s, text):
    """Post to the Mattermost incoming webhook (when set). A Mattermost problem never stops the sync: only a warning."""
    if not s.get("mattermost_url"):
        return
    body = {"text": text, "username": s["mattermost_username"]}
    if s.get("mattermost_channel"):
        body["channel"] = s["mattermost_channel"]
    req = urllib.request.Request(s["mattermost_url"], data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        ctx = None if s.get("verify_tls", True) else ssl._create_unverified_context()
        urllib.request.urlopen(req, timeout=15, context=ctx).close()
    except (urllib.error.URLError, OSError) as e:
        print(f"docmost_sync: warning: Mattermost message not sent: {getattr(e, 'reason', e)}", file=sys.stderr)


def editor(page):
    """Who last changed the page in Docmost."""
    who = page.get("lastUpdatedBy") or {}
    return who.get("name") or who.get("email") or "someone"


# ------------------------------------------------------------------ the file <-> page
def split_title(text, fallback):
    """'# Title\\n\\nbody' -> ('Title', 'body'); no first heading: the file name is the title."""
    m = re.match(r"\s*#\s+(.+?)\s*#*\s*\n", text + "\n")
    if m:
        return m.group(1).strip(), text[m.end():].lstrip("\n")
    return fallback, text


def digest(text):
    return hashlib.sha256(text.replace("\r\n", "\n").strip().encode()).hexdigest()


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def page_url(base, p):
    return f"{base}/s/{p['space']['slug']}/p/{p['slugId']}" if p.get("space") else f"{base}/p/{p['slugId']}"


def push(dm, s, path, args):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    title, body = split_title(text, os.path.splitext(os.path.basename(path))[0])
    if args.title:
        title = args.title
    state_path = os.path.join(os.path.dirname(os.path.abspath(path)), STATE_NAME)
    state, key = load_state(state_path), os.path.basename(path)
    known = state.get(key) or {}
    page = dm.page(known["pageId"]) if known.get("pageId") else None
    old, old_title = "", None                   # the page before this push (for the Mattermost message)

    if page:
        if not args.force and known.get("remote") and digest(page.get("content") or "") != known["remote"]:
            raise DocmostError(f"{title!r} was edited in Docmost since the last sync: pull first "
                               f"(or push --force to overwrite those edits)")
        old, old_title = page.get("content") or "", page.get("title")
        dm.replace(page["id"], title, body)
        what = "updated"
    else:
        space = dm.space(args.space or s["space"])
        found = None if args.new else dm.root_page(space["id"], title)
        if found and not args.force:
            raise DocmostError(f"the space already has a page {title!r} that this file is not linked to: "
                               f"push --force replaces it, push --new makes a second one")
        if found:
            prev = dm.page(found["id"]) or {}
            old, old_title = prev.get("content") or "", prev.get("title")
            dm.replace(found["id"], title, body)
            page, what = {"id": found["id"]}, "replaced"
        else:
            page, what = dm.create(space["id"], title, body, args.parent), "created"

    page = dm.page(page["id"])                  # as Docmost keeps it, to see later edits made there
    new = page.get("content") or ""
    state[key] = {"pageId": page["id"], "title": title, "remote": digest(new), "local": digest(text),
                  "url": page_url(s["url"], page), "seen": digest(new), "seen_text": new}
    save_state(state_path, state)
    url = state[key]["url"]
    print(f"{what}: {title} -> {url}")
    if what == "created":
        notify(s, f"📄 **[{title}]({url})** created in Docmost by {s['by']} ({len(new.strip().splitlines())} lines)")
    elif digest(old) != digest(new) or old_title != title:
        notify(s, change_message("📝", title, url, f"updated from the file by {s['by']}", old, new))


def pull(dm, s, path, args):
    state_path = os.path.join(os.path.dirname(os.path.abspath(path)), STATE_NAME)
    state, key = load_state(state_path), os.path.basename(path)
    known = state.get(key)
    if not known:
        raise DocmostError(f"{key} is not linked to a page yet: push it first")
    page = dm.page(known["pageId"])
    if not page:
        raise DocmostError(f"the page of {key} is gone from Docmost (deleted?): push makes it again")
    if os.path.exists(path) and not args.force:
        with open(path, encoding="utf-8") as f:
            if digest(f.read()) != known.get("local"):
                raise DocmostError(f"{key} has changes that were not pushed: push first (or pull --force to lose them)")
    title = (page.get("title") or known.get("title") or "").strip()
    text = (f"# {title}\n\n" if title else "") + (page.get("content") or "").strip() + "\n"
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    new = page.get("content") or ""
    known.update(title=title, remote=digest(new), local=digest(text), url=page_url(s["url"], page),
                 seen=digest(new), seen_text=new)
    save_state(state_path, state)
    print(f"pulled: {title} -> {path}")


def check(dm, s, path, args):
    """Was the page edited in Docmost since we last saw it (push, pull or check)? Then tell Mattermost, once.
    The file is not touched, and push still asks for a pull first."""
    state_path = os.path.join(os.path.dirname(os.path.abspath(path)), STATE_NAME)
    state, key = load_state(state_path), os.path.basename(path)
    known = state.get(key)
    if not known:
        raise DocmostError(f"{key} is not linked to a page yet: push it first")
    title, url = known.get("title") or key, known.get("url", "")
    page = dm.page(known["pageId"])
    if not page:
        if not known.get("gone"):
            notify(s, f"🗑 **{title}** is gone from Docmost (deleted?). It was {url}")
            known["gone"] = True
            save_state(state_path, state)
        print(f"gone: {title}")
        return
    new = page.get("content") or ""
    title, url = (page.get("title") or title).strip(), page_url(s["url"], page)
    if digest(new) == known.get("seen", known.get("remote")) and not known.get("gone"):
        print(f"no changes: {title}")
        return
    who = editor(page)
    if known.get("seen_text") is not None:
        notify(s, change_message("✏️", title, url, f"edited in Docmost by {who}", known["seen_text"], new))
    else:                                       # linked before this version: no earlier text to compare with
        notify(s, f"✏️ **[{title}]({url})** edited in Docmost by {who}")
    known.update(seen=digest(new), seen_text=new, gone=False, url=url)
    save_state(state_path, state)
    print(f"changed: {title} (edited by {who})")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Markdown file <-> Docmost page")
    ap.add_argument("command", choices=["spaces", "push", "pull", "url", "check"])
    ap.add_argument("files", nargs="*", metavar="file", help="the Markdown file (check: one or more)")
    ap.add_argument("--config", help="settings file (default: docmost_sync.ini next to this script)")
    ap.add_argument("--url"), ap.add_argument("--email"), ap.add_argument("--space")
    ap.add_argument("--title", help="push: page title (default: the file's first # heading)")
    ap.add_argument("--parent", help="push, first time: put the page under this page id")
    ap.add_argument("--new", action="store_true", help="push: make a new page even if one with this title exists")
    ap.add_argument("--force", action="store_true", help="overwrite edits on the other side")
    ap.add_argument("--insecure", action="store_true", help="accept a self-signed certificate")
    ap.add_argument("--by", help="the name in the Mattermost messages of a push (default: user@host)")
    ap.add_argument("--no-notify", action="store_true", help="no Mattermost message this time")
    args = ap.parse_args(argv)
    args.file = args.files[0] if args.files else None
    try:
        if args.command != "spaces" and not args.files:
            raise DocmostError(f"{args.command}: which file?")
        if args.command in ("push", "pull", "url") and len(args.files) > 1:
            raise DocmostError(f"{args.command}: one file at a time")
        if args.command == "url":
            known = load_state(os.path.join(os.path.dirname(os.path.abspath(args.file)), STATE_NAME)).get(os.path.basename(args.file))
            if not known:
                raise DocmostError(f"{args.file} is not linked to a page yet: push it first")
            print(known["url"])
            return 0
        s = settings(args)
        dm = Docmost(s["url"], s["email"], s["password"], s["verify_tls"])
        if args.command == "spaces":
            for sp in dm.spaces():
                print(f"{sp.get('slug', ''):20}  {sp.get('name', '')}")
        elif args.command == "push":
            push(dm, s, args.file, args)
        elif args.command == "pull":
            pull(dm, s, args.file, args)
        else:
            failed = 0
            for f in args.files:                # one bad file does not stop the others
                try:
                    check(dm, s, f, args)
                except (DocmostError, OSError) as e:
                    print(f"docmost_sync: {f}: {e}", file=sys.stderr)
                    failed += 1
            return 1 if failed else 0
        return 0
    except (DocmostError, OSError) as e:
        print(f"docmost_sync: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

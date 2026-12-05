# IONLAN Docmost API

Put a Markdown file in Docmost as a page people edit there, and get their edits back into the file.

It uses the REST API the Docmost web app itself uses, with a normal Docmost account: it works on a self-hosted
Docmost (free edition; checked against the v0.98 source). Python 3.8+, standard library only.

## Use

```sh
python3 docmost_sync.py spaces                            # the spaces you can use (slug, name)
python3 docmost_sync.py push ../IONLAN-IPs-and-ports.md   # file -> Docmost page (made the first time, replaced after)
python3 docmost_sync.py pull ../IONLAN-IPs-and-ports.md   # Docmost page -> file (the edits made in Docmost)
python3 docmost_sync.py url  ../IONLAN-IPs-and-ports.md   # the page's link
python3 docmost_sync.py check ../IONLAN-IPs-and-ports.md  # edited in Docmost since we last looked? -> Mattermost
```

| Option | |
|---|---|
| `--space S` | the space (slug or name), instead of the settings |
| `--title T` | push: the page title (default: the file's first `# ` heading) |
| `--parent ID` | push, first time: put the page under this page |
| `--new` | push: make a new page even when the space already has one with this title |
| `--force` | overwrite the edits on the other side |
| `--insecure` | accept a self-signed certificate |
| `--by NAME` | push: the name in the Mattermost message (default: `user@host`) |
| `--no-notify` | no Mattermost message this time |

- The page title is the file's first `# ` heading; it is not repeated in the page body, and `pull` puts it back.
- Which file is which page is kept in `.docmost-pages.json` next to the Markdown file.
- **Nothing is overwritten without asking:** `push` stops when the page was edited in Docmost since the last
  push/pull (pull first, or `--force`); `pull` stops when the file has changes that were not pushed yet.

## Changes to Mattermost

Set a Mattermost **incoming webhook** (`mattermost_url`; in Mattermost: Integrations → Incoming Webhooks) and every
change is posted, with the page link, who made it and the changed lines:

| When | Message |
|---|---|
| `push` makes the page | 📄 **IP addresses and ports** created in Docmost by maxim (132 lines) |
| `push` changes the page | 📝 **IP addresses and ports** updated from the file by maxim (+1 / -0 lines), and the lines |
| someone edits the page in Docmost (seen by `check`) | ✏️ **IP addresses and ports** edited in Docmost by Jan (+2 / -1 lines), and the lines |
| the page was deleted in Docmost (seen by `check`) | 🗑 **IP addresses and ports** is gone from Docmost |

A `push` that changes nothing posts nothing. Each edit made in Docmost is posted once. When Mattermost cannot be
reached, the sync still works (a warning only).

The free Docmost sends no webhooks of its own, so `check` asks Docmost for changes; run it from cron, e.g. every
5 minutes on the machine that has the files:

```cron
*/5 * * * *  cd /opt/IONLAN-Docmost-API && python3 docmost_sync.py check /srv/docs/*.md
```

`check` does not change the file; `push` still asks for a `pull` first when the page was edited in Docmost.

## Settings

Copy [docmost_sync.ini.example](docmost_sync.ini.example) to `docmost_sync.ini` next to the script and fill it in,
or use the environment variables `DOCMOST_URL`, `DOCMOST_EMAIL`, `DOCMOST_PASSWORD` (or `DOCMOST_PASSWORD_FILE`),
`DOCMOST_SPACE` and `DOCMOST_MATTERMOST_URL`. Command-line options win over all of these.

The account must be able to edit in the space and must not use two-factor login (the script cannot answer the code).

## API calls it makes

| Call | For |
|---|---|
| `POST /api/auth/login` `{email, password}` | sign in; the `authToken` cookie is then sent as `Authorization: Bearer …` |
| `POST /api/spaces` | list the spaces |
| `POST /api/pages/sidebar-pages` `{spaceId}` | find a page with the same title at the top of the space |
| `POST /api/pages/create` `{spaceId, title, content, format: "markdown"}` | make the page |
| `POST /api/pages/update` `{pageId, title, content, format: "markdown", operation: "replace"}` | replace its content (goes through Docmost's live editing, so open editors get it) |
| `POST /api/pages/info` `{pageId, format: "markdown"}` | read it back as Markdown |

Every answer comes wrapped as `{"data": …, "success": true}`.

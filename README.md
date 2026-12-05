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
```

| Option | |
|---|---|
| `--space S` | the space (slug or name), instead of the settings |
| `--title T` | push: the page title (default: the file's first `# ` heading) |
| `--parent ID` | push, first time: put the page under this page |
| `--new` | push: make a new page even when the space already has one with this title |
| `--force` | overwrite the edits on the other side |
| `--insecure` | accept a self-signed certificate |

- The page title is the file's first `# ` heading; it is not repeated in the page body, and `pull` puts it back.
- Which file is which page is kept in `.docmost-pages.json` next to the Markdown file.
- **Nothing is overwritten without asking:** `push` stops when the page was edited in Docmost since the last
  push/pull (pull first, or `--force`); `pull` stops when the file has changes that were not pushed yet.

## Settings

Copy [docmost_sync.ini.example](docmost_sync.ini.example) to `docmost_sync.ini` next to the script and fill it in,
or use the environment variables `DOCMOST_URL`, `DOCMOST_EMAIL`, `DOCMOST_PASSWORD` (or `DOCMOST_PASSWORD_FILE`) and
`DOCMOST_SPACE`. Command-line options win over both.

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

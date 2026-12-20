# searx-lens

<img width="2520" height="1311" alt="image" src="https://github.com/user-attachments/assets/87f65393-ec3f-4bcc-96d7-870c430e0365" />

A lightweight, zero-dependency search frontend for [SearXNG](https://docs.searxng.org/) with domain ranking, custom lenses, `!bangs`, instant offline tools, and optional streaming local LLM chat.

Built as two standalone files: a Python standard-library proxy (`server.py`) and a single-file frontend (`index.html`).

## Features

- **Domain Ranking:** Boost (`↑`), lower (`↓`), or block (`✕`) domains directly from search results with instant client-side re-sorting and an Undo toast. Rules persist in `~/.config/local-search/rules.json`.
- **Lenses & Custom Filters:** Built-in tabs (`All`, `Forums`, `Code & Docs`, `News`, `Images`, `Videos`, `Science`) plus user-defined lenses configurable in Settings.
- **Smart Omnibox & `!bangs`:** Live search suggestions via SearXNG's `/autocompleter`, local query history (`localStorage`), `!bang` autocomplete (`Tab`/`Enter`), and custom bangs in Settings.
- **Offline Instant Evaluators:** Safe recursive-descent math calculator (`2^16`, `sqrt(144)`), hex/binary conversions (`0xff`, `0b1010`), `#RRGGBB` color swatches, and Unix timestamp decoding.
- **Streaming Local AI Chat:** Optional integration with any OpenAI-compatible `/v1/chat/completions` endpoint using Server-Sent Events (SSE), collapsible `reasoning_content`, clickable `[1]` source citations, and **Deep** mode (fetches and extracts text from the top 3 public result pages before answering).
- **Optional Kiwix Integration:** Displays local offline Kiwix matches in a right-hand rail when `KIWIX_URL` is configured.
- **Images & Videos:** Responsive image grid with an interactive Lightbox (`←`/`→`, `Esc`) and video cards with duration badges.
- **Keyboard-First Navigation:** `/` or `Ctrl+K` (focus), `j`/`k` (navigate), `Enter` (open), `a` (AI chat), `1`–`9` (switch lens), `?` (cheatsheet).

## Requirements

- Python 3.10+
- A running **SearXNG** instance with JSON output enabled in `settings.yml`:

```yaml
search:
  formats:
    - html
    - json
```

## Quick Start

```bash
git clone https://github.com/herabel/searx-lens.git
cd searx-lens
python3 server.py
```

Open `http://127.0.0.1:8889` in your browser.

### Environment Variables

| Variable | Default | Description |
|---|---|---|
| `SEARCH_PORT` | `8889` | HTTP listen port |
| `SEARXNG_URL` | `http://127.0.0.1:8888` | SearXNG base URL |
| `LLM_URL` | `http://127.0.0.1:8086` | OpenAI-compatible LLM base URL (local or cloud, e.g. OpenAI/OpenRouter/Groq) |
| `LLM_MODEL` | *(empty)* | Optional model name (e.g. `gpt-4o-mini`, `deepseek-chat`) |
| `LLM_API_KEY` | *(empty)* | Optional Bearer API key for OpenAI-compatible endpoints |
| `KIWIX_URL` | *(empty)* | Optional `kiwix-serve` base URL |
| `SEARCH_CONFIG_DIR` | `~/.config/local-search` | Directory for `rules.json` and `prefs.json` |

LLM URL, model, API key, Kiwix URL, domain rules, custom lenses, and custom bangs can also be configured from the Settings modal (`⚙`).

### Systemd User Service (Optional)

Create `~/.config/systemd/user/searx-lens.service`:

```ini
[Unit]
Description=Local Search Frontend
After=network-online.target

[Service]
Type=simple
WorkingDirectory=%h/searx-lens
ExecStart=/usr/bin/python3 %h/searx-lens/server.py
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now searx-lens.service
```

## License

[MIT](LICENSE)

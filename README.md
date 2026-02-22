# Intelligence Feed Aggregator

Automated open-source intelligence collection, processing, and reporting pipeline. Aggregates from 30+ sources spanning Western/allied, adversarial, independent, and non-Western perspectives, processes each item through Claude for structured extraction and translation, then synthesizes a periodic intelligence digest with source divergence analysis.

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                         config.yaml                              │
│  (sources, schedule, API keys, report format — edit this only)   │
└──────────────────────────────┬──────────────────────────────────┘
                               │
┌──────────────────────────────▼──────────────────────────────────┐
│  LAYER 1: COLLECTION                                             │
│  RSS feeds → feedparser                                          │
│  Web scraping → requests + BeautifulSoup                         │
│  Telegram channels → Telethon (optional setup)                   │
│  X/Twitter → API (optional setup)                                │
│                                                                  │
│  Output: Normalized items with source metadata                   │
└──────────────────────────────┬──────────────────────────────────┘
                               │
┌──────────────────────────────▼──────────────────────────────────┐
│  LAYER 2: PROCESSING (Claude API)                                │
│  • Translation (Chinese, Russian → English)                      │
│  • Key claim extraction                                          │
│  • Actor/event identification                                    │
│  • Significance rating (critical/high/medium/low)                │
│  • Source bias/framing annotation                                │
│  Output: Structured JSON per item                                │
└──────────────────────────────┬──────────────────────────────────┘
                               │
┌──────────────────────────────▼──────────────────────────────────┐
│  LAYER 3: SYNTHESIS (Claude API)                                 │
│  • Executive summary                                             │
│  • Developments grouped by region                                │
│  • Source divergence detection (Western vs adversarial framing)   │
│  • Flagged items requiring attention                             │
│  • Collection gap identification                                 │
└──────────────────────────────┬──────────────────────────────────┘
                               │
┌──────────────────────────────▼──────────────────────────────────┐
│  LAYER 4: DELIVERY                                               │
│  • Markdown report → local file                                  │
│  • Email digest → Gmail SMTP                                     │
│  • (Extensible: Notion, Slack, etc.)                             │
└─────────────────────────────────────────────────────────────────┘
```

## Quick Start

### 1. Clone and install

```bash
cd intel-feed
pip install -r requirements.txt
```

### 2. Configure

Edit `config.yaml`:

```yaml
api:
  anthropic_api_key: "sk-ant-..."  # Get from console.anthropic.com

email:
  enabled: true
  sender_email: "you@gmail.com"
  sender_password: "xxxx xxxx xxxx xxxx"  # Gmail App Password (see below)
  recipient_email: "you@gmail.com"
```

### 3. Run

```bash
# Single run
python main.py

# Scheduled (daemon mode, runs every N hours per config)
python main.py --schedule

# Test email delivery
python main.py --test-email

# List all configured sources
python main.py --list-sources
```

## Gmail App Password Setup

1. Enable **2-Factor Authentication** on your Google account
2. Go to [myaccount.google.com](https://myaccount.google.com) → Security → 2-Step Verification → App passwords
3. Create a new app password (name it "Intel Feed" or whatever)
4. Copy the 16-character password into `config.yaml` under `email.sender_password`

**Do not use your actual Gmail password.** App Passwords are revocable and scoped.

## Anthropic API Key

1. Go to [console.anthropic.com](https://console.anthropic.com/)
2. Create an API key
3. Add it to `config.yaml` under `api.anthropic_api_key`

The pipeline uses **Claude Sonnet** by default for cost efficiency. A typical 6-hour cycle with ~50 items will cost roughly $0.10-0.30 in API calls. You can switch to Haiku for cheaper runs or Opus for deeper analysis by changing `api.anthropic_model` in config.

## Telegram Setup (Optional)

Telegram channels (Rybar, Colonel Cassad, Fighterbomber, CIT) require extra setup:

1. Go to [my.telegram.org/apps](https://my.telegram.org/apps) and create an application
2. Add to `config.yaml`:
   ```yaml
   telegram:
     api_id: 12345678
     api_hash: "your_api_hash"
     phone: "+1XXXXXXXXXX"
   ```
3. `pip install telethon`
4. Uncomment the Telethon code in `collectors/__init__.py` (search for "UNCOMMENT")
5. Run once interactively to authenticate: `python -c "from telethon.sync import TelegramClient; TelegramClient('intel_feed_session', API_ID, 'API_HASH').start()"`

## Adding or Removing Sources

Edit `config.yaml`. Each source entry looks like:

```yaml
- name: "Source Display Name"
  type: rss              # rss | scrape | telegram | x_api
  endpoint: "https://..."  # URL, RSS feed, or channel handle
  regions: ["russia_ukraine", "cyber_tech"]
  perspective: adversarial  # western_allied | adversarial | independent | non_western
  reliability: medium       # high | medium | low
  framing_note: "Brief context for the LLM about this source's bias"
  enabled: true             # Set to false to disable without deleting
```

No Python changes needed. The pipeline reads the config fresh on each run.

## Report Output

Reports are saved to `./reports/` as timestamped markdown files. A `latest_digest.md` is always maintained for quick access.

### Report Sections

1. **Executive Summary** — 3-5 sentence overview of the most significant developments
2. **Developments by Region** — Items grouped by geographic area with significance ratings
3. **Source Divergences** — Where Western and adversarial sources disagree on the same event (most analytically valuable section)
4. **Flagged Items** — Items requiring analyst attention with recommended actions
5. **Collection Gaps** — Regions or topics with no coverage in the window
6. **Raw Items Appendix** — Full list of all collected items by source

## Project Structure

```
intel-feed/
├── config.yaml          # THE config file — edit this, not code
├── main.py              # CLI entry point
├── requirements.txt     # Python dependencies
├── collectors/
│   └── __init__.py      # RSS, scrape, Telegram, X collectors
├── processors/
│   └── __init__.py      # Claude API processing + synthesis
├── reports/
│   └── __init__.py      # Markdown formatting + email delivery
├── utils/
│   └── __init__.py      # Config loading, logging
├── cache/
│   └── seen_items.json  # Dedup cache (auto-generated)
├── logs/                # Log files (auto-generated)
└── reports/             # Output reports (auto-generated)
```

## Running as a Background Service

### Linux (systemd)

Create `/etc/systemd/system/intel-feed.service`:

```ini
[Unit]
Description=Intelligence Feed Aggregator
After=network.target

[Service]
Type=simple
User=YOUR_USERNAME
WorkingDirectory=/path/to/intel-feed
ExecStart=/usr/bin/python3 main.py --schedule
Restart=on-failure
RestartSec=60

[Install]
WantedBy=multi-user.target
```

Then: `sudo systemctl enable --now intel-feed`

### macOS (launchd)

Create `~/Library/LaunchAgents/com.intelfeed.plist` — or just run in a tmux/screen session.

### Windows (Task Scheduler)

Use Task Scheduler to run `python main.py` on your preferred interval, or run `python main.py --schedule` in a persistent terminal.

## API Cost Estimates

| Cycle Size | Items | Est. API Calls | Est. Cost |
|-----------|-------|---------------|-----------|
| Light     | ~20   | ~22           | ~$0.05    |
| Normal    | ~50   | ~52           | ~$0.15    |
| Heavy     | ~100  | ~102          | ~$0.30    |

Costs are for Claude Sonnet. Each item = 1 extraction call. Each cycle = 1 synthesis call. Translation adds ~1 call per non-English item.

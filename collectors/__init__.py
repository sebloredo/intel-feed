"""
Layer 1: COLLECTION
Each source type has its own ingestion method.
Collected items are normalized into a standard schema before processing.
"""
import feedparser
import requests
import hashlib
import json
import logging
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from bs4 import BeautifulSoup
from typing import Optional

logger = logging.getLogger("intel-feed.collectors")

# --- Standardized Item Schema ---
# Every collector outputs items in this format:
# {
#     "id":           str,    # unique hash of source + title/content
#     "source_name":  str,    # from config
#     "source_meta":  dict,   # perspective, reliability, framing_note, regions
#     "title":        str,
#     "content":      str,    # full text or summary
#     "url":          str,    # link to original
#     "published_at": str,    # ISO timestamp
#     "collected_at": str,    # when we grabbed it
#     "language":     str,    # detected or assumed language code
#     "raw":          dict,   # original data for debugging
# }


def generate_item_id(source_name: str, title: str, url: str = "") -> str:
    """Generate a deterministic ID for deduplication."""
    raw = f"{source_name}:{title}:{url}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def build_source_meta(source_config: dict) -> dict:
    """Extract metadata fields from source config for downstream processing."""
    return {
        "perspective": source_config.get("perspective", "unknown"),
        "reliability": source_config.get("reliability", "unknown"),
        "framing_note": source_config.get("framing_note", ""),
        "regions": source_config.get("regions", []),
    }


# ===========================================================================
# RSS COLLECTOR
# ===========================================================================

def collect_rss(source: dict, since: datetime, max_items: int = 10) -> list:
    """
    Collect items from an RSS/Atom feed.
    
    Args:
        source: Source config dict from config.yaml
        since: Only return items published after this datetime
        max_items: Maximum items to return
    
    Returns:
        List of standardized item dicts
    """
    endpoint = source["endpoint"]
    name = source["name"]
    logger.info(f"[RSS] Collecting from {name}: {endpoint}")
    
    try:
        feed = feedparser.parse(endpoint)
        
        if feed.bozo and not feed.entries:
            logger.warning(f"[RSS] Feed error for {name}: {feed.bozo_exception}")
            return []
        
        items = []
        meta = build_source_meta(source)
        
        for entry in feed.entries[:max_items * 2]:  # grab extra, filter by date
            # Parse publication date
            pub_date = None
            for date_field in ["published_parsed", "updated_parsed", "created_parsed"]:
                parsed = getattr(entry, date_field, None)
                if parsed:
                    try:
                        pub_date = datetime(*parsed[:6], tzinfo=timezone.utc)
                    except Exception:
                        pass
                    break
            
            if pub_date and pub_date < since:
                continue
            
            # Extract content
            content = ""
            if hasattr(entry, "content") and entry.content:
                content = entry.content[0].get("value", "")
            elif hasattr(entry, "summary"):
                content = entry.summary or ""
            elif hasattr(entry, "description"):
                content = entry.description or ""
            
            # Strip HTML tags for cleaner processing
            if content:
                soup = BeautifulSoup(content, "html.parser")
                content = soup.get_text(separator=" ", strip=True)
            
            title = getattr(entry, "title", "Untitled")
            url = getattr(entry, "link", "")
            
            item = {
                "id": generate_item_id(name, title, url),
                "source_name": name,
                "source_meta": meta,
                "title": title,
                "content": content[:5000],  # cap content length
                "url": url,
                "published_at": pub_date.isoformat() if pub_date else datetime.now(timezone.utc).isoformat(),
                "collected_at": datetime.now(timezone.utc).isoformat(),
                "language": _guess_language(name, content),
                "raw": {"type": "rss", "feed_title": feed.feed.get("title", "")},
            }
            items.append(item)
            
            if len(items) >= max_items:
                break
        
        logger.info(f"[RSS] Collected {len(items)} items from {name}")
        return items
    
    except Exception as e:
        logger.error(f"[RSS] Failed to collect from {name}: {e}")
        return []


# ===========================================================================
# WEB SCRAPER COLLECTOR
# ===========================================================================

def collect_scrape(source: dict, since: datetime, max_items: int = 10) -> list:
    """
    Collect items by scraping a web page for headlines/articles.
    Uses a generic approach: finds headline-like elements and extracts text + links.
    
    For production use, you'd add source-specific parsers for better extraction.
    """
    endpoint = source["endpoint"]
    name = source["name"]
    logger.info(f"[SCRAPE] Collecting from {name}: {endpoint}")
    
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7,ru;q=0.6",
        }
        resp = requests.get(endpoint, headers=headers, timeout=30)
        resp.raise_for_status()
        
        # Try to detect encoding properly (important for Chinese/Russian sources)
        resp.encoding = resp.apparent_encoding or "utf-8"
        
        soup = BeautifulSoup(resp.text, "html.parser")
        meta = build_source_meta(source)
        items = []
        
        # Generic headline extraction strategy:
        # Look for <a> tags inside heading elements or common article containers
        seen_urls = set()
        
        # Strategy 1: Headlines in h1-h4 tags with links
        for heading in soup.find_all(["h1", "h2", "h3", "h4"]):
            link = heading.find("a")
            if link and link.get("href"):
                url = _resolve_url(endpoint, link["href"])
                title = link.get_text(strip=True)
                if url not in seen_urls and len(title) > 10:
                    seen_urls.add(url)
                    items.append(_make_scrape_item(name, title, url, "", meta))
        
        # Strategy 2: Article-like containers
        for article in soup.find_all(["article", "div"], class_=re.compile(
            r"(article|story|headline|news-item|card)", re.I
        )):
            link = article.find("a")
            if link and link.get("href"):
                url = _resolve_url(endpoint, link["href"])
                if url in seen_urls:
                    continue
                title = ""
                # Look for a heading inside the article
                heading = article.find(["h1", "h2", "h3", "h4"])
                if heading:
                    title = heading.get_text(strip=True)
                if not title:
                    title = link.get_text(strip=True)
                if title and len(title) > 10:
                    seen_urls.add(url)
                    # Try to get a summary/description
                    summary = ""
                    p = article.find("p")
                    if p:
                        summary = p.get_text(strip=True)
                    items.append(_make_scrape_item(name, title, url, summary, meta))
        
        items = items[:max_items]
        logger.info(f"[SCRAPE] Collected {len(items)} items from {name}")
        return items
    
    except Exception as e:
        logger.error(f"[SCRAPE] Failed to collect from {name}: {e}")
        return []


def _make_scrape_item(name, title, url, content, meta):
    return {
        "id": generate_item_id(name, title, url),
        "source_name": name,
        "source_meta": meta,
        "title": title,
        "content": content[:5000],
        "url": url,
        "published_at": datetime.now(timezone.utc).isoformat(),  # scrapes don't always have dates
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "language": _guess_language(name, title + " " + content),
        "raw": {"type": "scrape"},
    }


def _resolve_url(base: str, href: str) -> str:
    """Resolve relative URLs."""
    if href.startswith("http"):
        return href
    from urllib.parse import urljoin
    return urljoin(base, href)


# ===========================================================================
# TELEGRAM COLLECTOR (Stub - requires Telethon setup)
# ===========================================================================

def collect_telegram(source: dict, since: datetime, max_items: int = 10) -> list:
    """
    Collect messages from a Telegram public channel.
    
    SETUP REQUIRED:
    1. pip install telethon
    2. Get API credentials from https://my.telegram.org/apps
    3. Add to config.yaml:
         telegram:
           api_id: YOUR_API_ID
           api_hash: "YOUR_API_HASH"
           phone: "+1XXXXXXXXXX"
    4. Run `python -m collectors.telegram_setup` to authenticate
    
    Until setup is complete, this returns an empty list with a warning.
    """
    name = source["name"]
    channel = source["endpoint"]
    logger.warning(
        f"[TELEGRAM] Telegram collector not configured for {name} (@{channel}). "
        f"See README.md for Telethon setup instructions."
    )
    
    # -----------------------------------------------------------------------
    # UNCOMMENT AND CONFIGURE WHEN READY:
    # -----------------------------------------------------------------------
    # from telethon.sync import TelegramClient
    # from telethon.tl.functions.messages import GetHistoryRequest
    # 
    # api_id = config["telegram"]["api_id"]
    # api_hash = config["telegram"]["api_hash"]
    # 
    # client = TelegramClient("intel_feed_session", api_id, api_hash)
    # client.start()
    # 
    # channel_entity = client.get_entity(channel)
    # messages = client.get_messages(channel_entity, limit=max_items)
    # 
    # items = []
    # meta = build_source_meta(source)
    # for msg in messages:
    #     if msg.date < since:
    #         continue
    #     items.append({
    #         "id": generate_item_id(name, str(msg.id), channel),
    #         "source_name": name,
    #         "source_meta": meta,
    #         "title": f"{name} - {msg.date.strftime('%Y-%m-%d %H:%M')}",
    #         "content": msg.text or "",
    #         "url": f"https://t.me/{channel}/{msg.id}",
    #         "published_at": msg.date.isoformat(),
    #         "collected_at": datetime.now(timezone.utc).isoformat(),
    #         "language": _guess_language(name, msg.text or ""),
    #         "raw": {"type": "telegram", "channel": channel},
    #     })
    # 
    # client.disconnect()
    # return items
    # -----------------------------------------------------------------------
    
    return []


# ===========================================================================
# X / TWITTER COLLECTOR
# ===========================================================================

def collect_x_api(source: dict, since: datetime, max_items: int = 10, _config: dict = None) -> list:
    """
    Collect recent tweets from an X/Twitter account via the v2 API.
    
    Requires X API Basic tier ($100/month) with a Bearer Token.
    Set x_api.bearer_token in config.yaml.
    
    Uses the User Tweet Timeline endpoint:
      GET /2/users/:id/tweets
    
    First call for a new handle requires a user lookup to get the numeric ID,
    which is then cached locally.
    """
    name = source["name"]
    handle = source["endpoint"]  # Twitter handle without @
    
    # Get bearer token from config
    bearer_token = None
    if _config:
        bearer_token = _config.get("x_api", {}).get("bearer_token")
    
    if not bearer_token or bearer_token == "YOUR_X_BEARER_TOKEN":
        logger.warning(
            f"[X_API] X/Twitter API not configured for {name} (@{handle}). "
            f"Set x_api.bearer_token in config.yaml."
        )
        return []
    
    headers = {
        "Authorization": f"Bearer {bearer_token}",
        "User-Agent": "IntelFeedAggregator/1.0",
    }
    
    skip_retweets = True
    skip_replies = True
    max_tweets = max_items
    if _config:
        skip_retweets = _config.get("x_api", {}).get("skip_retweets", True)
        skip_replies = _config.get("x_api", {}).get("skip_replies", True)
        max_tweets = _config.get("x_api", {}).get("max_tweets_per_account", max_items)
    
    try:
        # Step 1: Resolve handle → numeric user ID (cached)
        user_id = _get_x_user_id(handle, headers)
        if not user_id:
            logger.error(f"[X_API] Could not resolve user ID for @{handle}")
            return []
        
        # Step 2: Fetch recent tweets
        params = {
            "max_results": min(max_tweets * 2, 100),  # grab extra for filtering
            "tweet.fields": "created_at,text,public_metrics,referenced_tweets,entities,attachments",
            "media.fields": "url,preview_image_url,type,width,height",
            "expansions": "attachments.media_keys",
            "start_time": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        
        # Exclude retweets and/or replies if configured
        excludes = []
        if skip_retweets:
            excludes.append("retweets")
        if skip_replies:
            excludes.append("replies")
        if excludes:
            params["exclude"] = ",".join(excludes)
        
        url = f"https://api.twitter.com/2/users/{user_id}/tweets"
        resp = requests.get(url, headers=headers, params=params, timeout=30)
        
        if resp.status_code == 429:
            reset_time = resp.headers.get("x-rate-limit-reset", "unknown")
            logger.warning(f"[X_API] Rate limited on @{handle}. Reset at: {reset_time}")
            return []
        
        resp.raise_for_status()
        data = resp.json()
        
        tweets = data.get("data", [])
        if not tweets:
            logger.info(f"[X_API] No new tweets from @{handle} in collection window")
            return []
        
        # Build media lookup: media_key → media object
        media_lookup = {}
        for media in data.get("includes", {}).get("media", []):
            media_lookup[media["media_key"]] = media
        
        meta = build_source_meta(source)
        items = []
        
        for tweet in tweets[:max_tweets]:
            tweet_id = tweet["id"]
            text = tweet.get("text", "")
            created = tweet.get("created_at", "")
            
            # Extract images at original resolution
            images = []
            media_keys = tweet.get("attachments", {}).get("media_keys", [])
            for mk in media_keys:
                media = media_lookup.get(mk)
                if media and media.get("type") == "photo" and media.get("url"):
                    # Request original/4K resolution
                    orig_url = media["url"] + "?name=orig"
                    images.append({
                        "url": orig_url,
                        "width": media.get("width"),
                        "height": media.get("height"),
                    })
            
            # Parse URLs from entities for linking
            urls = []
            if "entities" in tweet and "urls" in tweet["entities"]:
                for u in tweet["entities"]["urls"]:
                    expanded = u.get("expanded_url", "")
                    if expanded and "twitter.com" not in expanded and "x.com" not in expanded:
                        urls.append(expanded)
            
            # Build content with any linked URLs noted
            content = text
            if urls:
                content += "\n\nLinked: " + ", ".join(urls)
            
            tweet_url = f"https://x.com/{handle}/status/{tweet_id}"
            
            pub_date = None
            if created:
                try:
                    pub_date = datetime.fromisoformat(created.replace("Z", "+00:00"))
                except ValueError:
                    pub_date = datetime.now(timezone.utc)
            
            # Engagement metrics for significance heuristic
            metrics = tweet.get("public_metrics", {})
            
            item = {
                "id": generate_item_id(name, tweet_id, handle),
                "source_name": name,
                "source_meta": meta,
                "title": f"@{handle}: {text[:120]}{'...' if len(text) > 120 else ''}",
                "content": content[:5000],
                "url": tweet_url,
                "published_at": pub_date.isoformat() if pub_date else datetime.now(timezone.utc).isoformat(),
                "collected_at": datetime.now(timezone.utc).isoformat(),
                "language": _guess_language(name, text),
                "images": images,  # list of {"url", "width", "height"}
                "raw": {
                    "type": "x_api",
                    "handle": handle,
                    "tweet_id": tweet_id,
                    "metrics": metrics,
                    "linked_urls": urls,
                    "image_count": len(images),
                },
            }
            items.append(item)
        
        logger.info(f"[X_API] Collected {len(items)} tweets from @{handle}")
        return items
    
    except requests.exceptions.HTTPError as e:
        if e.response is not None and e.response.status_code == 401:
            logger.error(f"[X_API] Authentication failed for @{handle}. Check bearer_token.")
        else:
            logger.error(f"[X_API] HTTP error for @{handle}: {e}")
        return []
    except Exception as e:
        logger.error(f"[X_API] Failed to collect from @{handle}: {e}")
        return []


# --- X User ID Cache ---

_X_USER_ID_CACHE_FILE = Path("cache/x_user_ids.json")


def _load_x_user_cache() -> dict:
    """Load cached handle → user_id mappings."""
    if _X_USER_ID_CACHE_FILE.exists():
        try:
            with open(_X_USER_ID_CACHE_FILE, "r") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_x_user_cache(cache: dict):
    """Save handle → user_id mappings."""
    _X_USER_ID_CACHE_FILE.parent.mkdir(exist_ok=True)
    with open(_X_USER_ID_CACHE_FILE, "w") as f:
        json.dump(cache, f, indent=2)


def _get_x_user_id(handle: str, headers: dict) -> Optional[str]:
    """
    Resolve a Twitter handle to a numeric user ID.
    Caches results to avoid burning API calls on repeated lookups.
    """
    cache = _load_x_user_cache()
    handle_lower = handle.lower()
    
    if handle_lower in cache:
        return cache[handle_lower]
    
    try:
        url = f"https://api.twitter.com/2/users/by/username/{handle}"
        resp = requests.get(url, headers=headers, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        
        user_id = data.get("data", {}).get("id")
        if user_id:
            cache[handle_lower] = user_id
            _save_x_user_cache(cache)
            logger.debug(f"[X_API] Resolved @{handle} → {user_id}")
            return user_id
        
        logger.warning(f"[X_API] No user found for @{handle}")
        return None
    
    except Exception as e:
        logger.error(f"[X_API] User lookup failed for @{handle}: {e}")
        return None


# ===========================================================================
# DISPATCHER
# ===========================================================================

COLLECTORS = {
    "rss": collect_rss,
    "scrape": collect_scrape,
    "telegram": collect_telegram,
    "x_api": collect_x_api,
}


def collect_from_source(source: dict, since: datetime, max_items: int = 10, config: dict = None) -> list:
    """Dispatch to the appropriate collector based on source type."""
    collector_type = source.get("type", "rss")
    collector_fn = COLLECTORS.get(collector_type)
    
    if not collector_fn:
        logger.error(f"Unknown collector type: {collector_type} for {source['name']}")
        return []
    
    # X API collector needs config for bearer token
    if collector_type == "x_api":
        return collector_fn(source, since, max_items, _config=config)
    
    return collector_fn(source, since, max_items)


def collect_all(config: dict) -> list:
    """
    Run collection across all enabled sources.
    Returns a flat list of all collected items.
    """
    from utils import get_enabled_sources
    
    window_hours = config["report"].get("collection_window_hours", 6)
    since = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    max_per_source = config["report"].get("max_items_per_source", 10)
    
    sources = get_enabled_sources(config)
    logger.info(f"Starting collection from {len(sources)} enabled sources (window: {window_hours}h)")
    
    all_items = []
    for source in sources:
        try:
            items = collect_from_source(source, since, max_per_source, config=config)
            all_items.extend(items)
        except Exception as e:
            logger.error(f"Collection failed for {source['name']}: {e}")
    
    # Deduplicate by item ID
    seen = set()
    unique_items = []
    for item in all_items:
        if item["id"] not in seen:
            seen.add(item["id"])
            unique_items.append(item)
    
    logger.info(f"Collection complete: {len(unique_items)} unique items from {len(sources)} sources")
    return unique_items


# ===========================================================================
# DEDUP CACHE
# ===========================================================================

CACHE_FILE = Path("cache/seen_items.json")


def load_seen_cache() -> set:
    """Load previously seen item IDs to avoid reprocessing."""
    if CACHE_FILE.exists():
        try:
            with open(CACHE_FILE, "r") as f:
                data = json.load(f)
                return set(data.get("ids", []))
        except Exception:
            return set()
    return set()


def save_seen_cache(ids: set):
    """Save seen item IDs. Keeps last 10,000 to prevent unbounded growth."""
    CACHE_FILE.parent.mkdir(exist_ok=True)
    # Keep only the most recent 10k IDs
    recent = list(ids)[-10000:]
    with open(CACHE_FILE, "w") as f:
        json.dump({"ids": recent, "updated": datetime.now(timezone.utc).isoformat()}, f)


def filter_new_items(items: list) -> list:
    """Filter out items we've already processed."""
    seen = load_seen_cache()
    new_items = [i for i in items if i["id"] not in seen]
    # Update cache with all current IDs
    seen.update(i["id"] for i in items)
    save_seen_cache(seen)
    return new_items


# ===========================================================================
# HELPERS
# ===========================================================================

def _guess_language(source_name: str, text: str) -> str:
    """
    Rough language detection based on source name and character analysis.
    For production, use langdetect or similar library.
    """
    name_lower = source_name.lower()
    
    # Known Chinese sources
    if any(kw in name_lower for kw in ["guancha", "sina", "caixin", "liberty times", "udn"]):
        return "zh"
    
    # Known Russian sources
    if any(kw in name_lower for kw in ["rybar", "cassad", "kommersant", "meduza", "fighterbomber"]):
        return "ru"
    
    # Check for CJK characters
    if text:
        cjk_count = sum(1 for c in text if '\u4e00' <= c <= '\u9fff')
        cyrillic_count = sum(1 for c in text if '\u0400' <= c <= '\u04ff')
        if cjk_count > len(text) * 0.1:
            return "zh"
        if cyrillic_count > len(text) * 0.1:
            return "ru"
    
    return "en"

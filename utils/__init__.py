"""Utility functions for config loading and logging."""
import yaml
import logging
import os
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv


def load_config(config_path: str = "config.yaml") -> dict:
    """Load YAML config, then override secrets from .env file."""
    # Load .env from the same directory as config
    env_path = Path(config_path).parent / ".env"
    load_dotenv(env_path)

    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with open(path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    # Validate required fields
    required = ["api", "sources", "report"]
    for key in required:
        if key not in config:
            raise ValueError(f"Missing required config section: {key}")

    # --- Override secrets from environment variables ---
    # .env values take priority over anything in config.yaml
    if os.getenv("ANTHROPIC_API_KEY"):
        config["api"]["anthropic_api_key"] = os.getenv("ANTHROPIC_API_KEY")

    if os.getenv("X_BEARER_TOKEN"):
        config.setdefault("x_api", {})
        config["x_api"]["bearer_token"] = os.getenv("X_BEARER_TOKEN")

    if os.getenv("EMAIL_SENDER"):
        config.setdefault("email", {})
        config["email"]["sender_email"] = os.getenv("EMAIL_SENDER")
    if os.getenv("EMAIL_PASSWORD"):
        config.setdefault("email", {})
        config["email"]["sender_password"] = os.getenv("EMAIL_PASSWORD")
    if os.getenv("EMAIL_RECIPIENT"):
        config.setdefault("email", {})
        config["email"]["recipient_email"] = os.getenv("EMAIL_RECIPIENT")

    if os.getenv("TELEGRAM_API_ID"):
        config.setdefault("telegram", {})
        config["telegram"]["api_id"] = int(os.getenv("TELEGRAM_API_ID"))
    if os.getenv("TELEGRAM_API_HASH"):
        config.setdefault("telegram", {})
        config["telegram"]["api_hash"] = os.getenv("TELEGRAM_API_HASH")
    if os.getenv("TELEGRAM_PHONE"):
        config.setdefault("telegram", {})
        config["telegram"]["phone"] = os.getenv("TELEGRAM_PHONE")

    # Validate API key is set (from either source)
    api_key = config["api"].get("anthropic_api_key", "")
    if not api_key or api_key == "YOUR_ANTHROPIC_API_KEY":
        raise ValueError("Set ANTHROPIC_API_KEY in .env or anthropic_api_key in config.yaml")

    return config


def get_enabled_sources(config: dict) -> list:
    """Return only enabled sources from config."""
    return [s for s in config["sources"] if s.get("enabled", True)]


def get_sources_by_region(config: dict, region_tag: str) -> list:
    """Return enabled sources that cover a given region."""
    return [
        s for s in get_enabled_sources(config)
        if region_tag in s.get("regions", [])
    ]


def get_sources_by_perspective(config: dict, perspective: str) -> list:
    """Return enabled sources matching a perspective tag."""
    return [
        s for s in get_enabled_sources(config)
        if s.get("perspective") == perspective
    ]


def setup_logging(level: str = "INFO") -> logging.Logger:
    """Configure and return the application logger."""
    logger = logging.getLogger("intel-feed")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    
    # Console handler
    ch = logging.StreamHandler()
    ch.setLevel(logging.DEBUG)
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    ch.setFormatter(formatter)
    logger.addHandler(ch)
    
    # File handler
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    fh = logging.FileHandler(
        log_dir / f"intel-feed-{datetime.now().strftime('%Y%m%d')}.log"
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(formatter)
    logger.addHandler(fh)
    
    return logger


def ensure_dirs(config: dict):
    """Create necessary output directories."""
    Path(config["report"]["output_dir"]).mkdir(parents=True, exist_ok=True)
    Path("logs").mkdir(exist_ok=True)
    Path("cache").mkdir(exist_ok=True)

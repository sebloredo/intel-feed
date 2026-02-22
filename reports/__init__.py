"""
Layer 3 & 4: REPORT GENERATION & DELIVERY
Formats synthesized intelligence into readable markdown reports.
Delivers via local file and/or email.
"""
import json
import logging
import requests
import smtplib
import time
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Optional

logger = logging.getLogger("intel-feed.reports")


# ===========================================================================
# MARKDOWN REPORT FORMATTER
# ===========================================================================

def format_markdown_report(report_data: dict, processed_items: list, config: dict) -> str:
    """
    Format the synthesized report data into a clean markdown document.
    """
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    window = config["report"].get("collection_window_hours", 6)
    
    total_items = len(processed_items)
    sources_hit = len(set(i["source_name"] for i in processed_items))
    
    lines = []
    
    # --- Header ---
    lines.append(f"# Intelligence Digest — {datetime.now(timezone.utc).strftime('%d %b %Y')}")
    lines.append("")
    lines.append(f"**Generated:** {timestamp}  ")
    lines.append(f"**Collection Window:** {window} hours  ")
    lines.append(f"**Items Processed:** {total_items} from {sources_hit} sources  ")
    lines.append(f"**Classification:** UNCLASSIFIED // OPEN SOURCE")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # --- Executive Summary ---
    lines.append("## Executive Summary")
    lines.append("")
    lines.append(report_data.get("executive_summary", "*No executive summary generated.*"))
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # --- Developments by Region ---
    lines.append("## Developments by Region")
    lines.append("")
    
    regions = report_data.get("developments_by_region", [])
    if regions:
        for region in regions:
            lines.append(f"### {region['region']}")
            lines.append("")
            lines.append(f"*{region.get('summary', '')}*")
            lines.append("")
            
            for item in region.get("items", []):
                sig = item.get("significance", "").upper()
                sig_badge = _significance_badge(sig)
                lines.append(f"- {sig_badge} **{item['headline']}**")
                sources = ", ".join(item.get("sources", []))
                if sources:
                    lines.append(f"  - Sources: {sources}")
                if item.get("detail"):
                    lines.append(f"  - {item['detail']}")
                lines.append("")
            
            lines.append("")
    else:
        lines.append("*No regional developments to report.*")
        lines.append("")
    
    lines.append("---")
    lines.append("")
    
    # --- Source Divergences (most analytically valuable section) ---
    lines.append("## Source Divergences")
    lines.append("")
    lines.append("*Where Western/allied and adversarial/non-Western sources disagree on the same event.*")
    lines.append("")
    
    divergences = report_data.get("source_divergences", [])
    if divergences:
        for i, div in enumerate(divergences, 1):
            lines.append(f"### Divergence {i}: {div['topic']}")
            lines.append("")
            lines.append(f"**Western/Allied Reporting:** {div.get('western_position', 'N/A')}")
            lines.append("")
            lines.append(f"**Adversarial/Non-Western Reporting:** {div.get('adversarial_position', 'N/A')}")
            lines.append("")
            lines.append(f"**Assessment:** {div.get('assessment', 'N/A')}")
            lines.append("")
            sources = ", ".join(div.get("sources_involved", []))
            if sources:
                lines.append(f"*Sources: {sources}*")
            lines.append("")
    else:
        lines.append("*No significant source divergences detected in this collection window.*")
        lines.append("")
    
    lines.append("---")
    lines.append("")
    
    # --- Flagged Items ---
    lines.append("## Flagged Items")
    lines.append("")
    lines.append("*Items requiring analyst attention.*")
    lines.append("")
    
    flagged = report_data.get("flagged_items", [])
    if flagged:
        for item in flagged:
            lines.append(f"- **{item['headline']}** ({item.get('source', 'Unknown')})")
            lines.append(f"  - Reason: {item.get('reason', 'N/A')}")
            if item.get("recommended_action"):
                lines.append(f"  - Action: {item['recommended_action']}")
            lines.append("")
    else:
        lines.append("*No items flagged for attention.*")
        lines.append("")
    
    # --- Cross-Regional Threads ---
    threads = report_data.get("cross_regional_threads", [])
    if threads:
        lines.append("---")
        lines.append("")
        lines.append("## Cross-Regional Threads")
        lines.append("")
        lines.append("*Patterns and connections spanning multiple regions.*")
        lines.append("")
        
        for thread in threads:
            regions_str = ", ".join(thread.get("regions_involved", []))
            lines.append(f"- **{thread.get('thread', 'N/A')}** ({regions_str})")
            if thread.get("assessment"):
                lines.append(f"  - {thread['assessment']}")
            lines.append("")
    
    # --- Collection Gaps ---
    gaps = report_data.get("collection_gaps", [])
    if gaps:
        lines.append("---")
        lines.append("")
        lines.append("## Collection Gaps")
        lines.append("")
        for gap in gaps:
            lines.append(f"- {gap}")
        lines.append("")
    
    # --- Raw Items Appendix ---
    if "raw_items_appendix" in config["report"].get("sections", []):
        lines.append("---")
        lines.append("")
        lines.append("## Appendix: Raw Collected Items")
        lines.append("")
        lines.append("<details>")
        lines.append("<summary>Click to expand (all items from this collection window)</summary>")
        lines.append("")
        
        # Group by source
        by_source = {}
        for item in processed_items:
            src = item["source_name"]
            if src not in by_source:
                by_source[src] = []
            by_source[src].append(item)
        
        for src_name, items in sorted(by_source.items()):
            perspective = items[0]["source_meta"]["perspective"] if items else "unknown"
            lines.append(f"### {src_name} [{perspective}]")
            lines.append("")
            for item in items:
                title = item.get("translated_title", item["title"])
                url = item.get("url", "")
                sig = ""
                if item.get("analysis"):
                    sig = item["analysis"].get("significance", "")
                sig_str = f" {_significance_badge(sig.upper())}" if sig else ""
                
                if url:
                    lines.append(f"- [{title}]({url}){sig_str}")
                else:
                    lines.append(f"- {title}{sig_str}")
                
                if item.get("images"):
                    img_count = len(item["images"])
                    lines.append(f"  - {img_count} image{'s' if img_count > 1 else ''} attached (view at source)")
            lines.append("")
        
        lines.append("</details>")
        lines.append("")
    
    # --- Footer ---
    lines.append("---")
    lines.append("")
    lines.append(f"*This digest was automatically generated from open-source intelligence feeds. "
                  f"All assessments reflect source reporting, not classified information. "
                  f"Source perspective and reliability ratings are annotated throughout.*")
    
    return "\n".join(lines)


def _significance_badge(sig: str) -> str:
    """Return an emoji badge for significance levels."""
    badges = {
        "CRITICAL": "🔴",
        "HIGH": "🟠",
        "MEDIUM": "🟡",
        "LOW": "⚪",
    }
    return badges.get(sig, "")


def _download_image(url: str, images_dir: Path, item_id: str) -> Optional[str]:
    """
    Download an image to the local images directory.
    Returns the relative path for markdown embedding, or None on failure.
    
    Images are saved at original/4K resolution from X.
    Skips download if the file already exists (dedup by item_id).
    """
    try:
        # Determine filename from URL and item ID
        ext = ".jpg"  # X images are almost always JPEG
        if ".png" in url:
            ext = ".png"
        filename = f"{item_id}{ext}"
        filepath = images_dir / filename
        
        # Skip if already downloaded
        if filepath.exists() and filepath.stat().st_size > 0:
            return f"images/{filename}"
        
        # Download with timeout
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }
        resp = requests.get(url, headers=headers, timeout=30, stream=True)
        resp.raise_for_status()
        
        # Verify it's actually an image
        content_type = resp.headers.get("content-type", "")
        if "image" not in content_type and "octet-stream" not in content_type:
            logger.warning(f"[IMG] Non-image content-type for {url}: {content_type}")
            return None
        
        # Save to disk
        with open(filepath, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)
        
        size_kb = filepath.stat().st_size / 1024
        logger.debug(f"[IMG] Downloaded {filename} ({size_kb:.0f} KB)")
        return f"images/{filename}"
    
    except Exception as e:
        logger.warning(f"[IMG] Failed to download {url}: {e}")
        return None


# ===========================================================================
# FILE OUTPUT
# ===========================================================================

def save_report(markdown: str, config: dict) -> Path:
    """Save the markdown report to the configured output directory."""
    output_dir = Path(config["report"]["output_dir"])
    output_dir.mkdir(parents=True, exist_ok=True)
    
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    filename = f"intel_digest_{timestamp}.md"
    filepath = output_dir / filename
    
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(markdown)
    
    logger.info(f"Report saved to: {filepath}")
    
    # Also maintain a "latest" symlink/copy for easy access
    latest = output_dir / "latest_digest.md"
    with open(latest, "w", encoding="utf-8") as f:
        f.write(markdown)
    
    return filepath


# ===========================================================================
# EMAIL DELIVERY
# ===========================================================================

def send_email_report(markdown: str, config: dict) -> bool:
    """
    Send the report via email.
    Uses Gmail SMTP by default — requires an App Password (not your regular password).
    
    To set up Gmail App Passwords:
    1. Enable 2-Factor Authentication on your Google account
    2. Go to myaccount.google.com → Security → App passwords
    3. Generate a password for "Mail" on "Other (Intel Feed)"
    4. Put that 16-character password in config.yaml
    """
    email_config = config.get("email", {})
    
    if not email_config.get("enabled", False):
        logger.info("Email delivery disabled in config")
        return False
    
    try:
        sender = email_config["sender_email"]
        password = email_config["sender_password"]
        recipient = email_config["recipient_email"]
        smtp_server = email_config.get("smtp_server", "smtp.gmail.com")
        smtp_port = email_config.get("smtp_port", 587)
        
        if password == "YOUR_APP_PASSWORD":
            logger.warning("Email not configured — still using placeholder password in config.yaml")
            return False
        
        # Build email
        msg = MIMEMultipart("alternative")
        date_str = datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC")
        msg["Subject"] = f"Intelligence Digest — {date_str}"
        msg["From"] = sender
        msg["To"] = recipient
        
        # Plain text version (the markdown itself)
        msg.attach(MIMEText(markdown, "plain", "utf-8"))
        
        # HTML version (basic conversion)
        html_body = _markdown_to_basic_html(markdown)
        msg.attach(MIMEText(html_body, "html", "utf-8"))
        
        # Send
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            if email_config.get("use_tls", True):
                server.starttls()
            server.login(sender, password)
            server.sendmail(sender, recipient, msg.as_string())
        
        logger.info(f"Report emailed to {recipient}")
        return True
    
    except Exception as e:
        logger.error(f"Email delivery failed: {e}")
        return False


def _markdown_to_basic_html(md: str) -> str:
    """Very basic markdown → HTML for email. Not a full parser."""
    import re
    
    html = md
    
    # Headers
    html = re.sub(r'^### (.+)$', r'<h3>\1</h3>', html, flags=re.MULTILINE)
    html = re.sub(r'^## (.+)$', r'<h2>\1</h2>', html, flags=re.MULTILINE)
    html = re.sub(r'^# (.+)$', r'<h1>\1</h1>', html, flags=re.MULTILINE)
    
    # Bold
    html = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', html)
    
    # Italic
    html = re.sub(r'\*(.+?)\*', r'<em>\1</em>', html)
    
    # Links
    html = re.sub(r'\[(.+?)\]\((.+?)\)', r'<a href="\2">\1</a>', html)
    
    # Line breaks
    html = re.sub(r'\n\n', '</p><p>', html)
    html = re.sub(r'\n', '<br>', html)
    
    # Horizontal rules
    html = html.replace('---', '<hr>')
    
    # Wrap in basic email template
    return f"""<!DOCTYPE html>
<html>
<head>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; 
       max-width: 800px; margin: 0 auto; padding: 20px; color: #1a1a1a; line-height: 1.6; }}
h1 {{ color: #1a1a2e; border-bottom: 2px solid #16213e; padding-bottom: 8px; }}
h2 {{ color: #16213e; border-bottom: 1px solid #e0e0e0; padding-bottom: 4px; margin-top: 24px; }}
h3 {{ color: #0f3460; }}
hr {{ border: none; border-top: 1px solid #e0e0e0; margin: 16px 0; }}
a {{ color: #1a73e8; }}
details {{ background: #f5f5f5; padding: 12px; border-radius: 4px; margin: 8px 0; }}
</style>
</head>
<body>
<p>{html}</p>
</body>
</html>"""


# ===========================================================================
# DELIVERY DISPATCHER
# ===========================================================================

def deliver_report(report_data: dict, processed_items: list, config: dict) -> dict:
    """
    Format and deliver the report through all configured channels.
    
    Returns a dict with delivery status for each channel.
    """
    # Format the markdown
    markdown = format_markdown_report(report_data, processed_items, config)
    
    results = {"markdown": None, "email": None}
    
    # Save to file
    try:
        filepath = save_report(markdown, config)
        results["markdown"] = str(filepath)
    except Exception as e:
        logger.error(f"Failed to save report: {e}")
    
    # Email delivery
    if config.get("email", {}).get("enabled", False):
        results["email"] = send_email_report(markdown, config)
    
    return results

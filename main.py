#!/usr/bin/env python3
"""
INTELLIGENCE FEED AGGREGATOR
=============================
Automated open-source intelligence collection, processing, and reporting.

Usage:
    python main.py                  # Run once (collect → process → report)
    python main.py --schedule       # Run on configured schedule (daemon mode)
    python main.py --test-email     # Send a test email to verify config
    python main.py --list-sources   # Show all configured sources and status
    python main.py --config FILE    # Use a custom config file path
"""
import argparse
import json
import sys
import time
import signal
from datetime import datetime, timezone
from pathlib import Path

# Ensure project root is on path
sys.path.insert(0, str(Path(__file__).parent))

from utils import load_config, setup_logging, ensure_dirs, get_enabled_sources
from collectors import collect_all, filter_new_items
from processors import IntelProcessor
from reports import deliver_report


def run_pipeline(config: dict, logger) -> dict:
    """
    Execute the full pipeline once:
    1. Collect from all enabled sources
    2. Filter out previously seen items
    3. Process each item via Claude API
    4. Synthesize into a report
    5. Deliver via markdown file + email
    
    Returns pipeline stats dict.
    """
    start_time = time.time()
    stats = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "items_collected": 0,
        "items_new": 0,
        "items_processed": 0,
        "report_generated": False,
        "delivery": {},
        "errors": [],
    }
    
    logger.info("=" * 60)
    logger.info("INTELLIGENCE FEED PIPELINE — RUN STARTING")
    logger.info("=" * 60)
    
    # --- Layer 1: Collection ---
    logger.info("--- LAYER 1: COLLECTION ---")
    try:
        all_items = collect_all(config)
        stats["items_collected"] = len(all_items)
    except Exception as e:
        logger.error(f"Collection layer failed: {e}")
        stats["errors"].append(f"Collection: {e}")
        return stats
    
    if not all_items:
        logger.warning("No items collected. Check source configurations and network connectivity.")
        return stats
    
    # Filter out already-seen items
    new_items = filter_new_items(all_items)
    stats["items_new"] = len(new_items)
    logger.info(f"New items after dedup: {len(new_items)} (of {len(all_items)} collected)")
    
    if not new_items:
        logger.info("No new items since last run. Skipping processing.")
        return stats
    
    # --- Layer 2: Processing ---
    logger.info("--- LAYER 2: PROCESSING ---")
    try:
        processor = IntelProcessor(config)
        processed_items = processor.process_all(new_items)
        stats["items_processed"] = sum(1 for i in processed_items if i.get("processed"))
    except Exception as e:
        logger.error(f"Processing layer failed: {e}")
        stats["errors"].append(f"Processing: {e}")
        return stats
    
    # --- Layer 3: Synthesis ---
    logger.info("--- LAYER 3: SYNTHESIS ---")
    try:
        report_data = processor.synthesize_report(processed_items, config)
        stats["report_generated"] = report_data is not None
    except Exception as e:
        logger.error(f"Synthesis layer failed: {e}")
        stats["errors"].append(f"Synthesis: {e}")
        # Still try to deliver a partial report with just raw items
        report_data = None
    
    if not report_data:
        logger.warning("Synthesis failed. Generating fallback report with raw items only.")
        report_data = _fallback_report(processed_items)
    
    # --- Layer 4: Delivery ---
    logger.info("--- LAYER 4: DELIVERY ---")
    try:
        delivery_results = deliver_report(report_data, processed_items, config)
        stats["delivery"] = delivery_results
    except Exception as e:
        logger.error(f"Delivery layer failed: {e}")
        stats["errors"].append(f"Delivery: {e}")
    
    elapsed = time.time() - start_time
    logger.info(f"Pipeline complete in {elapsed:.1f}s")
    logger.info(f"Stats: {json.dumps(stats, indent=2, default=str)}")
    
    return stats


def _fallback_report(processed_items: list) -> dict:
    """Generate a minimal report structure when synthesis fails."""
    return {
        "executive_summary": "Synthesis unavailable. Raw items listed below by source.",
        "developments_by_region": [],
        "source_divergences": [],
        "flagged_items": [{
            "headline": "Synthesis Failed",
            "source": "System",
            "reason": "The LLM synthesis step failed. Review raw items manually.",
            "recommended_action": "Check logs for API errors. Items were still collected and processed individually."
        }],
        "collection_gaps": [],
    }


def run_scheduler(config: dict, logger):
    """
    Run the pipeline on a recurring schedule.
    Uses APScheduler for reliable cron-like scheduling.
    """
    try:
        from apscheduler.schedulers.blocking import BlockingScheduler
        from apscheduler.triggers.interval import IntervalTrigger
    except ImportError:
        logger.error(
            "APScheduler not installed. Install it with: pip install apscheduler\n"
            "Or run without --schedule for a single execution."
        )
        sys.exit(1)
    
    interval_hours = config["schedule"].get("interval_hours", 6)
    
    scheduler = BlockingScheduler()
    
    # Schedule the pipeline
    scheduler.add_job(
        run_pipeline,
        trigger=IntervalTrigger(hours=interval_hours),
        args=[config, logger],
        id="intel_pipeline",
        name=f"Intelligence Feed Pipeline (every {interval_hours}h)",
        next_run_time=datetime.now(),  # Run immediately on start
    )
    
    # Graceful shutdown handler
    def shutdown(signum, frame):
        logger.info("Shutdown signal received. Stopping scheduler...")
        scheduler.shutdown(wait=False)
        sys.exit(0)
    
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    
    logger.info(f"Scheduler started. Pipeline will run every {interval_hours} hours.")
    logger.info("Press Ctrl+C to stop.")
    
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped.")


def test_email(config: dict, logger):
    """Send a test email to verify SMTP configuration."""
    from reports import send_email_report
    
    test_markdown = f"""# Test Email — Intelligence Feed Aggregator

**Sent:** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}

This is a test email from your Intelligence Feed Aggregator.
If you're reading this, email delivery is working correctly.

---

*Configuration verified. You're good to go.*
"""
    
    logger.info("Sending test email...")
    success = send_email_report(test_markdown, config)
    
    if success:
        logger.info("Test email sent successfully! Check your inbox.")
    else:
        logger.error("Test email failed. Check your email config in config.yaml.")


def list_sources(config: dict):
    """Pretty-print all configured sources."""
    sources = config.get("sources", [])
    enabled = [s for s in sources if s.get("enabled", True)]
    disabled = [s for s in sources if not s.get("enabled", True)]
    
    print(f"\n{'='*70}")
    print(f"CONFIGURED SOURCES ({len(enabled)} enabled, {len(disabled)} disabled)")
    print(f"{'='*70}\n")
    
    # Group by perspective
    perspectives = {}
    for s in sources:
        p = s.get("perspective", "unknown")
        if p not in perspectives:
            perspectives[p] = []
        perspectives[p].append(s)
    
    perspective_labels = {
        "western_allied": "🔵 Western / Allied",
        "adversarial": "🔴 Adversarial",
        "independent": "🟢 Independent",
        "non_western": "🟡 Non-Western / Non-Aligned",
    }
    
    for perspective, label in perspective_labels.items():
        group = perspectives.get(perspective, [])
        if not group:
            continue
        
        print(f"\n{label}")
        print("-" * 50)
        for s in group:
            status = "✅" if s.get("enabled", True) else "❌"
            reliability = s.get("reliability", "?").upper()
            stype = s.get("type", "?")
            regions = ", ".join(s.get("regions", []))
            print(f"  {status} {s['name']}")
            print(f"     Type: {stype} | Reliability: {reliability} | Regions: {regions}")
    
    print(f"\n{'='*70}\n")


# ===========================================================================
# CLI ENTRY POINT
# ===========================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Intelligence Feed Aggregator — Automated OSINT collection and reporting",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py                    Run pipeline once
  python main.py --schedule         Run on recurring schedule
  python main.py --test-email       Verify email configuration
  python main.py --list-sources     Show all configured sources
  python main.py --config my.yaml   Use custom config file
        """
    )
    parser.add_argument("--schedule", action="store_true", help="Run on recurring schedule")
    parser.add_argument("--test-email", action="store_true", help="Send a test email")
    parser.add_argument("--list-sources", action="store_true", help="List all configured sources")
    parser.add_argument("--config", default="config.yaml", help="Path to config file (default: config.yaml)")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    
    args = parser.parse_args()
    
    # Setup logging
    logger = setup_logging(args.log_level)
    
    # Load config
    try:
        config = load_config(args.config)
    except (FileNotFoundError, ValueError) as e:
        print(f"Configuration error: {e}")
        sys.exit(1)
    
    ensure_dirs(config)
    
    # Dispatch to requested action
    if args.list_sources:
        list_sources(config)
    elif args.test_email:
        test_email(config, logger)
    elif args.schedule:
        run_scheduler(config, logger)
    else:
        stats = run_pipeline(config, logger)
        if stats.get("errors"):
            sys.exit(1)


if __name__ == "__main__":
    main()

"""
Layer 2: PROCESSING
Raw collected items are sent to Claude API for:
  - Translation (Chinese/Russian → English)
  - Key claim extraction
  - Actor and event identification
  - Significance assessment
  - Source bias/framing annotation
  - Structured JSON output
"""
import anthropic
import json
import logging
import time
from typing import Optional

logger = logging.getLogger("intel-feed.processors")


# ===========================================================================
# PROMPT TEMPLATES
# ===========================================================================

EXTRACTION_SYSTEM_PROMPT = """You are an intelligence analyst processing raw open-source 
intelligence items for a daily intelligence digest. Your task is to extract structured 
information from each item.

Output ONLY valid JSON matching the schema below. No markdown, no commentary, no backticks.

JSON Schema:
{
  "headline": "string - concise 1-line summary of the key development",
  "key_claims": ["string - each distinct factual claim made in the item"],
  "actors": ["string - named individuals, organizations, states, or groups mentioned"],
  "events": ["string - specific events, actions, or developments described"],
  "regions": ["string - geographic regions or countries involved"],
  "significance": "low | medium | high | critical",
  "significance_rationale": "string - why you rated it at this level",
  "new_information": true/false,
  "new_info_detail": "string - what specifically is new vs routine reporting, or null",
  "source_framing_assessment": "string - how the source's known bias/perspective shapes the presentation",
  "translation_note": "string - if translated, note any nuance lost or ambiguous terms, or null",
  "category": "military_ops | diplomatic | economic | cyber | domestic_politics | technology | humanitarian | other"
}

CRITICAL RULES:
- Extract claims as stated. Do NOT editorialize or add your own analysis.
- For adversarial/state sources, note what the framing reveals about intent.
- Flag items as "critical" significance only for: major military operations, leadership changes, 
  treaty/alliance changes, confirmed cyber attacks on critical infrastructure, or imminent threats.
- "high" = significant policy/military/economic development with strategic implications.
- "medium" = notable but expected or incremental development.
- "low" = routine reporting, minor update, or repetition of known information.
"""

TRANSLATION_PROMPT = """Translate the following {language} text to English. Preserve meaning 
precisely, including any propaganda terminology, military jargon, or political framing. 
If a term has no clean English equivalent, include the original in parentheses.

After the translation, add a brief note on any nuance that may be lost in translation.

Text to translate:
{text}"""


# ---------------------------------------------------------------------------
# RELEVANCE SCREENING — cheap pre-filter before full extraction
# ---------------------------------------------------------------------------

RELEVANCE_SYSTEM_PROMPT = """You are a relevance screener for a national security intelligence digest. 
Your job is to quickly determine if a collected item is worth full analysis.

INCLUDE (respond "RELEVANT"):
- Military operations, force movements, weapons deployments, defense posture changes
- Diplomatic developments, treaties, sanctions, foreign policy shifts
- Intelligence/espionage, cyber operations, information warfare
- Geopolitical tensions, territorial disputes, conflict escalation/de-escalation
- Political instability, coups, leadership changes, regime dynamics
- Economic warfare, trade conflicts, sanctions enforcement, energy security
- Critical infrastructure threats, supply chain disruptions of strategic importance
- Terrorism, counterterrorism, extremist movements
- Nuclear/WMD proliferation, arms control
- International law, war crimes, humanitarian crises tied to conflict
- Significant domestic policy with international implications
- Breaking news of genuine international importance (major disasters, assassinations, etc.)
- Technology with clear military/intelligence application (AI weapons, surveillance, etc.)

EXCLUDE (respond "IRRELEVANT"):
- Sports (Olympics, World Cup, Champions League, etc.)
- Entertainment, celebrities, pop culture
- Lifestyle, food, fashion, travel (unless directly tied to sanctions/strategic context)
- Routine weather, human interest stories
- Corporate earnings/business news unless strategically significant
- Local crime unless terrorism-related
- Social media drama, personal disputes between accounts
- Casual/conversational tweets (replies saying "thanks", "agreed", emoji-only, etc.)

Respond with ONLY one word: RELEVANT or IRRELEVANT"""

SYNTHESIS_SYSTEM_PROMPT = """You are a senior intelligence analyst producing a periodic 
intelligence digest from multiple open-source items that have already been individually 
processed and structured.

Your task is to synthesize these items into an analytical report. You will receive items 
as a JSON array with source metadata including perspective (western_allied, adversarial, 
independent, non_western) and reliability ratings.

REPORT STRUCTURE (output as JSON):
{{
  "executive_summary": "string - 3-5 sentences covering the most significant developments",
  "developments_by_region": [
    {{
      "region": "string",
      "summary": "string - 2-3 sentence overview",
      "items": [
        {{
          "headline": "string",
          "sources": ["string - source names"],
          "significance": "string",
          "detail": "string - 2-3 sentences"
        }}
      ]
    }}
  ],
  "source_divergences": [
    {{
      "topic": "string - what the disagreement is about",
      "western_position": "string - what allied/Western sources report",
      "adversarial_position": "string - what adversarial sources report",
      "assessment": "string - your analytical note on what the divergence reveals",
      "sources_involved": ["string"]
    }}
  ],
  "flagged_items": [
    {{
      "headline": "string",
      "source": "string",
      "reason": "string - why this is flagged for attention",
      "recommended_action": "string - what an analyst should do with this"
    }}
  ],
  "collection_gaps": ["string - topics or regions where no significant items were collected"]
}}

ANALYTICAL RULES:
- Source divergences are the most analytically valuable section. Surface ANY case where 
  Western and non-Western sources describe the same event differently.
- Flag items that: represent genuinely new information, contradict previous reporting, 
  indicate potential escalation, or suggest a shift in an actor's posture.
- Collection gaps are important: if a region had zero items, note it.
- Use ICD 203 analytic standards: express confidence levels, distinguish between what 
  sources report vs. what you assess, acknowledge uncertainty.
- Do NOT simply list items. Synthesize, connect, and contextualize.
"""


# ---------------------------------------------------------------------------
# BATCHED SYNTHESIS PROMPTS
# ---------------------------------------------------------------------------

REGIONAL_SYNTHESIS_PROMPT = """You are a senior intelligence analyst synthesizing open-source 
items for ONE geographic region or thematic area. You will receive pre-processed items 
with structured analysis already extracted.

Your task: produce a focused regional synthesis.

Output ONLY valid JSON:
{{
  "region_name": "string - clean display name for this region",
  "summary": "string - 2-4 sentences: what is happening in this region right now",
  "items": [
    {{
      "headline": "string - concise development headline",
      "sources": ["string - source names contributing to this assessment"],
      "significance": "critical | high | medium | low",
      "detail": "string - 2-3 sentences of analytical context",
      "has_visual": true/false
    }}
  ],
  "internal_divergences": [
    {{
      "topic": "string",
      "position_a": "string - one source/perspective's framing",
      "position_b": "string - contrasting source/perspective's framing",
      "sources": ["string"]
    }}
  ],
  "watch_items": ["string - developments to monitor in next collection cycle"]
}}

RULES:
- Consolidate items covering the same event into ONE entry with multiple sources.
- Order items by significance (critical first).
- Note where different-perspective sources (western vs adversarial) frame the same event differently.
- If an item has visual content (has_images=true), note this — maps and infographics add analytical value.
- Keep it tight. This feeds into a final cross-regional synthesis.
"""


FINAL_SYNTHESIS_PROMPT = """You are the senior editor of an intelligence digest. You have 
received per-region synthesis reports from your regional analysts. Your job is to produce 
the FINAL executive-level synthesis.

You must identify cross-regional patterns, source divergences, and the day's most critical items.

Output ONLY valid JSON:
{{
  "executive_summary": "string - 3-5 sentences. Lead with the single most significant development. Connect cross-regional threads. End with what to watch.",
  "developments_by_region": [
    {{
      "region": "string",
      "summary": "string - 2-3 sentence overview",
      "items": [
        {{
          "headline": "string",
          "sources": ["string"],
          "significance": "string",
          "detail": "string - 2-3 sentences"
        }}
      ]
    }}
  ],
  "source_divergences": [
    {{
      "topic": "string - what the disagreement is about",
      "western_position": "string - what allied/Western sources report",
      "adversarial_position": "string - what adversarial/non-Western sources report",
      "assessment": "string - what the divergence reveals about information operations, intent, or ground truth",
      "sources_involved": ["string"]
    }}
  ],
  "flagged_items": [
    {{
      "headline": "string",
      "source": "string",
      "reason": "string - why this needs analyst attention",
      "recommended_action": "string"
    }}
  ],
  "collection_gaps": ["string - regions or topics with insufficient coverage"],
  "cross_regional_threads": [
    {{
      "thread": "string - a pattern or connection spanning multiple regions",
      "regions_involved": ["string"],
      "assessment": "string - what this cross-regional pattern suggests"
    }}
  ]
}}

ANALYTICAL RULES:
- SOURCE DIVERGENCES are the most valuable section. Pull from regional internal_divergences 
  and identify any NEW cross-regional divergences (e.g., Russian sources framing Middle East 
  events differently from Western sources).
- CROSS-REGIONAL THREADS: identify when events in different regions are connected (e.g., 
  US force movements in Middle East + diplomatic activity in LatAm + energy disruptions).
- FLAG items that: contradict previous reporting, indicate escalation, suggest posture shifts, 
  or carry disproportionate strategic weight despite seeming minor.
- Use ICD 203 standards: confidence levels, source vs. assessment distinction.
- Prioritize ruthlessly. The executive summary should be readable in 30 seconds.
"""


# ===========================================================================
# API CLIENT
# ===========================================================================

class IntelProcessor:
    """Processes collected intelligence items via Claude API."""
    
    def __init__(self, config: dict):
        self.api_key = config["api"]["anthropic_api_key"]
        self.model = config["api"].get("anthropic_model", "claude-sonnet-4-20250514")
        self.client = anthropic.Anthropic(api_key=self.api_key)
        self._request_count = 0
        self._last_request_time = 0
    
    def _rate_limit_pause(self):
        """Simple rate limiting: minimum 0.5s between requests."""
        elapsed = time.time() - self._last_request_time
        if elapsed < 0.5:
            time.sleep(0.5 - elapsed)
        self._last_request_time = time.time()
        self._request_count += 1
    
    def _call_api(self, system_prompt: str, user_message: str, max_tokens: int = 4096) -> str:
        """Make a Claude API call with error handling and retries."""
        self._rate_limit_pause()
        
        for attempt in range(3):
            try:
                response = self.client.messages.create(
                    model=self.model,
                    max_tokens=max_tokens,
                    system=system_prompt,
                    messages=[{"role": "user", "content": user_message}],
                )
                return response.content[0].text
            
            except anthropic.RateLimitError:
                wait = (attempt + 1) * 10
                logger.warning(f"Rate limited, waiting {wait}s (attempt {attempt + 1}/3)")
                time.sleep(wait)
            
            except anthropic.APIError as e:
                logger.error(f"API error: {e}")
                if attempt < 2:
                    time.sleep(5)
                else:
                    raise
        
        raise RuntimeError("API call failed after 3 retries")
    
    def _parse_json_response(self, text: str) -> Optional[dict]:
        """Parse JSON from API response, handling common formatting issues."""
        # Strip markdown code blocks if present
        text = text.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text.rsplit("```", 1)[0]
        text = text.strip()
        
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            logger.warning(f"JSON parse error: {e}. Raw response: {text[:200]}...")
            return None
    
    # -------------------------------------------------------------------
    # TRANSLATION
    # -------------------------------------------------------------------
    
    def translate(self, text: str, language: str) -> str:
        """Translate non-English text to English via Claude."""
        if not text or language == "en":
            return text
        
        lang_names = {"zh": "Chinese", "ru": "Russian", "ar": "Arabic", "fa": "Persian"}
        lang_name = lang_names.get(language, language)
        
        prompt = TRANSLATION_PROMPT.format(language=lang_name, text=text[:4000])
        
        try:
            result = self._call_api(
                "You are a precise translator specializing in geopolitical and military content.",
                prompt,
                max_tokens=2048,
            )
            return result
        except Exception as e:
            logger.error(f"Translation failed: {e}")
            return text  # Return original on failure
    
    # -------------------------------------------------------------------
    # ITEM EXTRACTION
    # -------------------------------------------------------------------
    
    def process_item(self, item: dict) -> Optional[dict]:
        """
        Process a single collected item: translate if needed, then extract structured data.
        
        Returns the item with an added 'analysis' field containing structured extraction.
        """
        name = item["source_name"]
        logger.debug(f"Processing item from {name}: {item['title'][:60]}...")
        
        # Translate if needed
        content = item["content"]
        title = item["title"]
        
        if item.get("language", "en") != "en":
            logger.info(f"Translating {item['language']} content from {name}")
            content = self.translate(content, item["language"])
            title = self.translate(title, item["language"])
        
        # Build the extraction prompt with source context
        meta = item["source_meta"]
        
        # Note if images are attached
        image_note = ""
        images = item.get("images", [])
        if images:
            image_note = f"\nAttached Images: {len(images)} image(s) attached to this post (maps, infographics, or photos — not visible to you, but note their presence for the report)"
        
        user_msg = f"""Source: {name}
Perspective: {meta['perspective']}
Reliability: {meta['reliability']}
Source Context: {meta['framing_note']}{image_note}

Title: {title}

Content:
{content[:4000]}

URL: {item.get('url', 'N/A')}
Published: {item.get('published_at', 'Unknown')}"""
        
        try:
            raw_response = self._call_api(EXTRACTION_SYSTEM_PROMPT, user_msg, max_tokens=2048)
            analysis = self._parse_json_response(raw_response)
            
            if analysis:
                item["analysis"] = analysis
                item["processed"] = True
                # Store translated content
                if item.get("language", "en") != "en":
                    item["translated_title"] = title
                    item["translated_content"] = content
            else:
                item["analysis"] = None
                item["processed"] = False
                logger.warning(f"Failed to parse analysis for item from {name}")
            
            return item
        
        except Exception as e:
            logger.error(f"Processing failed for item from {name}: {e}")
            item["analysis"] = None
            item["processed"] = False
            return item
    
    def screen_relevance(self, item: dict) -> bool:
        """
        Cheap pre-screen: is this item relevant to national security/geopolitics?
        Uses a minimal prompt to avoid burning tokens on sports, entertainment, etc.
        Returns True if relevant, False if should be skipped.
        """
        title = item.get("title", "")
        content = item.get("content", "")[:500]  # Only need a snippet
        source = item.get("source_name", "")
        
        user_msg = f"Source: {source}\nTitle: {title}\nContent preview: {content}"
        
        try:
            result = self._call_api(
                RELEVANCE_SYSTEM_PROMPT,
                user_msg,
                max_tokens=10,  # Only need one word back
            )
            verdict = result.strip().upper()
            return "RELEVANT" in verdict
        except Exception as e:
            logger.warning(f"Relevance screening failed for {source}, including by default: {e}")
            return True  # Include on failure — better to over-include than miss something
    
    def process_all(self, items: list) -> list:
        """Process all collected items: screen for relevance, then extract."""
        total = len(items)
        logger.info(f"Screening {total} items for relevance...")
        
        # Phase 1: Relevance screening
        relevant = []
        skipped = 0
        for i, item in enumerate(items, 1):
            logger.info(f"[Screen {i}/{total}] {item['source_name']} - {item['title'][:50]}...")
            if self.screen_relevance(item):
                relevant.append(item)
            else:
                skipped += 1
                logger.info(f"  → Filtered out (irrelevant to national security)")
        
        logger.info(f"Relevance screening: {len(relevant)} relevant, {skipped} filtered out of {total}")
        
        # Phase 2: Full extraction on relevant items only
        processed = []
        rel_total = len(relevant)
        for i, item in enumerate(relevant, 1):
            logger.info(f"[{i}/{rel_total}] Processing: {item['source_name']} - {item['title'][:50]}...")
            result = self.process_item(item)
            if result:
                processed.append(result)
        
        successful = sum(1 for p in processed if p.get("processed"))
        logger.info(f"Processing complete: {successful}/{rel_total} items successfully analyzed ({skipped} pre-filtered)")
        return processed
    
    # -------------------------------------------------------------------
    # SYNTHESIS / REPORT GENERATION (BATCHED BY REGION)
    # -------------------------------------------------------------------
    
    def synthesize_report(self, processed_items: list, config: dict) -> Optional[dict]:
        """
        Layer 3: Batched synthesis.
        
        Step 1: Group items by region
        Step 2: Synthesize each region separately (parallel-safe, smaller prompts)
        Step 3: Final pass — executive summary, source divergences, flagged items
        
        This avoids hitting token limits on large collection cycles and produces
        better regional analysis since each call focuses on one area.
        """
        if not processed_items:
            logger.warning("No items to synthesize")
            return None
        
        analyzed = [i for i in processed_items if i.get("processed") and i.get("analysis")]
        
        if not analyzed:
            logger.warning("No successfully analyzed items to synthesize")
            return None
        
        # --- Step 1: Group by region ---
        # IMPORTANT: Use config-defined region tags (source_meta["regions"]) for bucketing,
        # NOT the free-text regions from LLM analysis. The LLM outputs arbitrary strings
        # like "Eastern Ukraine", "Donbas", "Russia" which creates duplicate/fragmented
        # buckets. The config tags (e.g. "russia_ukraine") are canonical.

        # Build a lookup of config region tags → display names
        config_regions = {r["tag"]: r["name"] for r in config.get("regions", [])}

        region_buckets = {}

        for item in analyzed:
            regions = item.get("source_meta", {}).get("regions", [])
            if not regions:
                regions = ["ungrouped"]

            for region in regions:
                region_key = region.strip().lower()
                if region_key not in region_buckets:
                    region_buckets[region_key] = []
                # Avoid adding the same item twice to the same bucket
                if item not in region_buckets[region_key]:
                    region_buckets[region_key].append(item)
        
        logger.info(f"Synthesis: {len(analyzed)} items across {len(region_buckets)} regions")
        
        # --- Step 2: Per-region synthesis ---
        regional_reports = {}
        
        for region_key, items in region_buckets.items():
            logger.info(f"Synthesizing region: {region_key} ({len(items)} items)")
            
            synthesis_items = []
            for item in items:
                synthesis_items.append({
                    "source_name": item["source_name"],
                    "source_perspective": item["source_meta"]["perspective"],
                    "source_reliability": item["source_meta"]["reliability"],
                    "title": item.get("translated_title", item["title"]),
                    "url": item.get("url", ""),
                    "analysis": item["analysis"],
                    "has_images": bool(item.get("images")),
                })
            
            region_display = config_regions.get(region_key, region_key.replace("_", " ").title())

            region_prompt = f"""Region: {region_display}
Items in this batch: {len(synthesis_items)}

Processed items:
{json.dumps(synthesis_items, separators=(",", ":"))}"""
            
            try:
                raw = self._call_api(
                    REGIONAL_SYNTHESIS_PROMPT,
                    region_prompt,
                    max_tokens=8192,
                )
                parsed = self._parse_json_response(raw)
                if parsed:
                    regional_reports[region_key] = parsed
                else:
                    logger.warning(f"Failed to parse regional synthesis for {region_key}")
            except Exception as e:
                logger.error(f"Regional synthesis failed for {region_key}: {e}")
        
        if not regional_reports:
            logger.error("All regional syntheses failed")
            return None
        
        # --- Step 3: Final executive synthesis ---
        logger.info("Generating final executive synthesis across all regions...")
        
        # Build compact summary of all regional reports for the final pass
        all_perspectives = set()
        for item in analyzed:
            all_perspectives.add(item["source_meta"]["perspective"])
        
        final_prompt = f"""Collection window: {config['report'].get('collection_window_hours', 6)} hours
Report generated: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}
Total items analyzed: {len(analyzed)}
Source perspectives present: {', '.join(all_perspectives)}

Regional synthesis reports:
{json.dumps(regional_reports, separators=(",", ":"))}"""
        
        try:
            raw = self._call_api(
                FINAL_SYNTHESIS_PROMPT,
                final_prompt,
                max_tokens=16384,
            )
            final_report = self._parse_json_response(raw)
            
            if final_report:
                # Merge regional developments into final report
                if "developments_by_region" not in final_report:
                    final_report["developments_by_region"] = []
                
                # Add any regional details not captured in final pass
                existing_regions = set()
                for d in final_report["developments_by_region"]:
                    existing_regions.add(d.get("region", "").lower())

                for region_key, rpt in regional_reports.items():
                    region_display = config_regions.get(region_key, region_key.replace("_", " ").title())
                    # Match against both the tag and the display name the LLM may have used
                    if region_display.lower() not in existing_regions and region_key not in existing_regions:
                        if rpt.get("items"):
                            final_report["developments_by_region"].append({
                                "region": region_display,
                                "summary": rpt.get("summary", ""),
                                "items": rpt.get("items", []),
                            })
                
                logger.info("Final synthesis complete")
                return final_report
            else:
                logger.error("Failed to parse final synthesis JSON")
                return None
        
        except Exception as e:
            logger.error(f"Final synthesis failed: {e}")
            return None

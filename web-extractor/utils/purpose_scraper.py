"""
Purpose Scraper

Infers the main use/purpose of websites using the Crawler and LLM.
Reuses existing infrastructure for minimal code duplication.
"""

import logging
from typing import Dict, List, Optional
from pathlib import Path

logger = logging.getLogger(__name__)


class PurposeScraper:
    """Scrapes and infers the main use/purpose of websites."""

    def __init__(self, crawler, llm, config: Optional[Dict] = None):
        """
        Initialize the purpose scraper.

        Args:
            crawler: Crawler instance (from utils.crawler.Crawler)
            llm: LLM instance (from utils.llm.AbstractLLM)
            config: Configuration dict (optional)
        """
        self.crawler = crawler
        self.llm = llm
        self.config = config or {}

    async def scrape_purpose_async(self, url: str, run_dir: Optional[str] = None) -> Dict:
        """
        Asynchronously scrape and infer purpose of a website.

        Args:
            url: URL to scrape
            run_dir: Optional directory to save screenshots and data.json

        Returns:
            Dict with keys:
                - url: Input URL
                - canonical_url: Final URL after redirects (if available)
                - title: Page title
                - meta_description: Meta description tag
                - main_purpose: Main use case inferred by LLM
                - category: Website category (e.g., SaaS, Blog, E-commerce)
                - target_users: Target audience
                - key_features: List of 3-5 key features
                - llm_confidence: Confidence score from LLM
                - error: Error message if scraping failed
        """
        result = {
            "url": url,
            "canonical_url": None,
            "title": None,
            "meta_description": None,
            "main_purpose": None,
            "category": None,
            "target_users": None,
            "key_features": [],
            "llm_confidence": None,
            "error": None,
        }

        try:
            # Step 1: Use Crawler to browse and capture the website
            logger.info(f"Crawling {url}...")
            crawler_result = await self.crawler.browse_and_capture(url)
            
            if not crawler_result:
                result["error"] = "Crawler returned no data"
                return result

            # Extract content
            html_content = crawler_result.get("html_content", "")
            visible_text = crawler_result.get("visible_text", "")
            
            # Step 2: Extract metadata using deterministic extraction
            from enrich_sites import deterministic_extract
            
            meta = deterministic_extract(html_content, visible_text)
            result["title"] = meta.get("title")
            result["meta_description"] = meta.get("meta_description")

            # Step 3: Prepare content for LLM
            # Combine title, meta, and visible text for the LLM to analyze
            llm_input_text = f"""
Website URL: {url}
Title: {result['title'] or 'N/A'}
Meta Description: {result['meta_description'] or 'N/A'}
Visible Content (first 2000 chars):
{visible_text[:2000]}
"""

            # Step 4: Call LLM to infer purpose and category
            logger.info(f"Inferring purpose for {url}...")
            purpose_prompt = f"""
Based on the following website content, provide a JSON response describing:
1. main_purpose: Brief 2-3 sentence description of the MAIN PURPOSE and PRIMARY USE CASE
2. category: Website category (e.g., SaaS, Blog, E-commerce, Social Media, News, Developer Tools, Community, Educational, Portfolio, etc.)
3. target_users: Who are the primary users/audience?
4. key_features: List of 3-5 key features or selling points observed from the content
5. confidence: Confidence score from 0-1 based on clarity of purpose

Website Content:
{llm_input_text}

Respond with ONLY valid JSON, no markdown or extra text. Example format:
{{
    "main_purpose": "...",
    "category": "...",
    "target_users": "...",
    "key_features": ["...", "...", "..."],
    "confidence": 0.85
}}
"""

            llm_response = await self.llm.generate_json(purpose_prompt, {})
            
            if llm_response:
                result["main_purpose"] = llm_response.get("main_purpose")
                result["category"] = llm_response.get("category")
                result["target_users"] = llm_response.get("target_users")
                result["key_features"] = llm_response.get("key_features", [])
                result["llm_confidence"] = llm_response.get("confidence", 0.5)
            else:
                result["error"] = "LLM returned no response"

            # Step 5: Save data.json if run_dir provided
            if run_dir:
                self._save_purpose_data(url, result, run_dir)

            logger.info(f"Successfully scraped purpose for {url}")

        except Exception as e:
            logger.error(f"Error scraping purpose for {url}: {e}")
            result["error"] = str(e)

        return result

    def scrape_purpose(self, url: str, run_dir: Optional[str] = None) -> Dict:
        """
        Synchronous wrapper for scrape_purpose_async.

        Note: This will run the async function in a new event loop.
        For better performance, use the async version directly in an async context.
        """
        import asyncio
        
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                # If already in async context, create a new loop
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor() as executor:
                    future = executor.submit(asyncio.run, self.scrape_purpose_async(url, run_dir))
                    return future.result()
            else:
                return asyncio.run(self.scrape_purpose_async(url, run_dir))
        except Exception as e:
            logger.error(f"Error in sync wrapper: {e}")
            return {
                "url": url,
                "error": f"Sync wrapper failed: {e}",
                "canonical_url": None,
                "title": None,
                "meta_description": None,
                "main_purpose": None,
                "category": None,
                "target_users": None,
                "key_features": [],
                "llm_confidence": None,
            }

    async def scrape_purposes_batch(
        self,
        urls: List[str],
        run_dir: Optional[str] = None,
        max_concurrent: int = 4
    ) -> List[Dict]:
        """
        Scrape purposes for multiple URLs concurrently.

        Args:
            urls: List of URLs to scrape
            run_dir: Optional directory to save data
            max_concurrent: Max concurrent scraping tasks

        Returns:
            List of purpose dicts
        """
        import asyncio
        
        semaphore = asyncio.Semaphore(max_concurrent)

        async def scrape_with_semaphore(url):
            async with semaphore:
                return await self.scrape_purpose_async(url, run_dir)

        tasks = [scrape_with_semaphore(url) for url in urls]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Handle exceptions
        final_results = []
        for url, result in zip(urls, results):
            if isinstance(result, Exception):
                final_results.append({
                    "url": url,
                    "error": str(result),
                    "canonical_url": None,
                    "title": None,
                    "meta_description": None,
                    "main_purpose": None,
                    "category": None,
                    "target_users": None,
                    "key_features": [],
                    "llm_confidence": None,
                })
            else:
                final_results.append(result)

        return final_results

    def _save_purpose_data(self, url: str, purpose_data: Dict, run_dir: str):
        """
        Save purpose data to JSON file in domain-specific folder.

        Args:
            url: Website URL (used to create domain folder)
            purpose_data: Purpose data dict
            run_dir: Run directory
        """
        import json
        from urllib.parse import urlparse

        try:
            domain = urlparse(url).netloc or url.replace("https://", "").replace("http://", "")
            domain_dir = Path(run_dir) / domain
            domain_dir.mkdir(parents=True, exist_ok=True)

            data_file = domain_dir / "purpose.json"
            with open(data_file, "w") as f:
                json.dump(purpose_data, f, indent=2)

            logger.info(f"Saved purpose data to {data_file}")
        except Exception as e:
            logger.warning(f"Could not save purpose data: {e}")


# Helper function to be called from extract_from_screenshots.py
def create_purpose_scraper(crawler, llm, config=None):
    """Factory function to create a PurposeScraper instance."""
    return PurposeScraper(crawler, llm, config)

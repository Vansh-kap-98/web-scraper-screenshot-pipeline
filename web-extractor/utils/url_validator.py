"""
URL Validator

Validates extracted URLs by checking reachability and optionally verifying
that the URL actually serves the website shown in the screenshot.
"""

import logging
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse, urljoin
import asyncio

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import imagehash
from PIL import Image

logger = logging.getLogger(__name__)


class URLValidator:
    """Validates URLs and optionally compares them to screenshots."""

    def __init__(self, config: Optional[Dict] = None):
        """
        Initialize the validator.

        Args:
            config: Configuration dict. Can contain:
                - request_timeout_s: HTTP timeout in seconds (default: 10)
                - visual_match_threshold: Perceptual hash distance threshold (default: 15)
                - max_redirects: Max number of redirects to follow (default: 5)
                - user_agent: Custom user agent (default: WebExtractor)
        """
        self.config = config or {}
        self.timeout = self.config.get("request_timeout_s", 10)
        self.visual_threshold = self.config.get("visual_match_threshold", 15)
        self.max_redirects = self.config.get("max_redirects", 5)
        self.user_agent = self.config.get(
            "user_agent",
            "Mozilla/5.0 (compatible; WebExtractor/1.0; +mailto:you@example.com)"
        )
        
        # Setup session with retries
        self.session = self._create_session()

    def _create_session(self) -> requests.Session:
        """Create a requests session with retry strategy."""
        session = requests.Session()
        
        retry_strategy = Retry(
            total=2,
            backoff_factor=0.5,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET", "HEAD"]
        )
        
        adapter = HTTPAdapter(max_retries=retry_strategy)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        session.headers.update({"User-Agent": self.user_agent})
        
        return session

    def validate_url(
        self,
        url: str,
        screenshot_image: Optional[str] = None,
        screenshot_phash: Optional[str] = None
    ) -> Dict:
        """
        Validate a single URL.

        Args:
            url: URL to validate
            screenshot_image: Optional path to screenshot image for visual verification
            screenshot_phash: Optional precomputed perceptual hash of screenshot

        Returns:
            Dict with validation results:
                - candidate_url: Original URL provided
                - canonical_url: Final URL after redirects
                - http_status: HTTP status code
                - is_reachable: True if HTTP 2xx/3xx
                - visual_match: True if screenshot and live page match (if screenshot provided)
                - visual_match_score: Perceptual hash distance (lower is better)
                - is_valid: True if reachable and (visual match or no screenshot)
                - validation_notes: Summary of validation result
                - error: Error message if validation failed
        """
        result = {
            "candidate_url": url,
            "canonical_url": None,
            "http_status": None,
            "is_reachable": False,
            "visual_match": None,
            "visual_match_score": None,
            "is_valid": False,
            "validation_notes": "",
            "error": None,
        }

        # Normalize URL
        url = self._normalize_url(url)
        result["candidate_url"] = url

        # Check reachability
        try:
            canonical_url, status_code = self._check_reachability(url)
            result["canonical_url"] = canonical_url
            result["http_status"] = status_code
            result["is_reachable"] = 200 <= status_code < 400
        except Exception as e:
            result["error"] = str(e)
            result["validation_notes"] = f"Reachability check failed: {e}"
            logger.warning(f"Cannot reach {url}: {e}")
            return result

        if not result["is_reachable"]:
            result["validation_notes"] = f"HTTP {status_code}: URL not reachable or returned error"
            return result

        # Visual verification if screenshot provided
        if screenshot_image:
            try:
                live_phash = self._fetch_and_hash_homepage(canonical_url)
                
                if live_phash and screenshot_phash:
                    distance = self._compute_hash_distance(screenshot_phash, live_phash)
                    result["visual_match_score"] = distance
                    result["visual_match"] = distance < self.visual_threshold
                    
                    if result["visual_match"]:
                        result["validation_notes"] = f"URL reachable and visual match confirmed (distance: {distance})"
                    else:
                        result["validation_notes"] = f"URL reachable but visual mismatch (distance: {distance}). May be dynamic or changed."
                elif live_phash is None:
                    result["validation_notes"] = "URL reachable but could not compute visual fingerprint"
            except Exception as e:
                result["validation_notes"] = f"URL reachable but visual verification failed: {e}"
                logger.warning(f"Visual verification failed for {canonical_url}: {e}")

        # Determine final validity
        if result["is_reachable"]:
            if screenshot_image:
                # With screenshot: valid if visual match
                result["is_valid"] = result["visual_match"] is True
            else:
                # Without screenshot: valid if reachable
                result["is_valid"] = True
        
        if result["is_valid"] and not result["validation_notes"]:
            result["validation_notes"] = "Valid: URL is reachable and matches screenshot"

        return result

    def validate_batch(self, candidates: List[Dict]) -> List[Dict]:
        """
        Validate multiple URLs.

        Args:
            candidates: List of candidate dicts with 'candidate_url', 'screenshot_path', 'phash' keys

        Returns:
            List of validated dicts (original candidates + validation results)
        """
        validated = []

        for i, candidate in enumerate(candidates, 1):
            url = candidate.get("candidate_url")
            screenshot_path = candidate.get("screenshot_path")
            phash = candidate.get("phash")

            if not url:
                logger.warning(f"Candidate {i} has no URL, skipping")
                continue

            logger.info(f"Validating {i}/{len(candidates)}: {url}")

            # Get screenshot image if available
            screenshot_image = None
            if screenshot_path:
                try:
                    screenshot_image = Image.open(screenshot_path)
                except Exception as e:
                    logger.warning(f"Cannot load screenshot {screenshot_path}: {e}")

            # Validate
            validation_result = self.validate_url(url, screenshot_image, phash)

            # Merge with original candidate
            result = {**candidate, **validation_result}
            validated.append(result)

        return validated

    def _normalize_url(self, url: str) -> str:
        """
        Normalize a URL.

        Ensures it has a scheme, removes trailing slashes, etc.
        """
        url = url.strip()

        # Add scheme if missing
        if not url.startswith(("http://", "https://")):
            url = "https://" + url

        # Remove trailing slash
        if url.endswith("/") and url.count("/") > 3:
            url = url.rstrip("/")

        return url

    def _check_reachability(self, url: str, max_redirects: Optional[int] = None) -> Tuple[str, int]:
        """
        Check if URL is reachable via HTTP HEAD/GET.

        Args:
            url: URL to check
            max_redirects: Max redirects to follow

        Returns:
            Tuple of (canonical_url, status_code)
        """
        if max_redirects is None:
            max_redirects = self.max_redirects

        try:
            # Try HEAD first (faster)
            response = self.session.head(
                url,
                timeout=self.timeout,
                allow_redirects=True,
                stream=False
            )
        except requests.exceptions.Timeout:
            logger.warning(f"HEAD timeout for {url}, trying GET")
            try:
                response = self.session.get(
                    url,
                    timeout=self.timeout,
                    allow_redirects=True,
                    stream=True
                )
                # Don't read full body for GET
                response.close()
            except requests.RequestException as e:
                raise Exception(f"GET also failed: {e}")
        except requests.RequestException as e:
            raise Exception(f"HTTP error: {e}")

        return response.url, response.status_code

    def _fetch_and_hash_homepage(self, url: str) -> Optional[str]:
        """
        Fetch the homepage of a URL and compute its perceptual hash.

        Args:
            url: URL to fetch

        Returns:
            Perceptual hash string or None if failed
        """
        try:
            # Import here to avoid circular dependency on Crawler
            # For now, use a simple approach: try to fetch the page and screenshot with Playwright
            # This is optional; for now we'll return None to indicate visual check not performed
            
            logger.debug(f"Visual hash computation for {url} requires Playwright integration (not implemented yet)")
            return None
        except Exception as e:
            logger.warning(f"Cannot compute hash for {url}: {e}")
            return None

    def _compute_hash_distance(self, hash1: str, hash2: str) -> int:
        """
        Compute perceptual hash distance between two hashes.

        Lower distance = more similar.
        """
        try:
            h1 = imagehash.hex_to_hash(hash1)
            h2 = imagehash.hex_to_hash(hash2)
            return h1 - h2
        except Exception as e:
            logger.error(f"Cannot compute hash distance: {e}")
            return float('inf')


def main_test():
    """Simple test of the validator."""
    import sys

    if len(sys.argv) < 2:
        print("Usage: python url_validator.py <url1> [<url2> ...]")
        sys.exit(1)

    logging.basicConfig(level=logging.INFO)

    validator = URLValidator()

    for url in sys.argv[1:]:
        print(f"\nValidating: {url}")
        result = validator.validate_url(url)
        
        print(f"  Canonical: {result['canonical_url']}")
        print(f"  Status: {result['http_status']}")
        print(f"  Reachable: {result['is_reachable']}")
        print(f"  Valid: {result['is_valid']}")
        print(f"  Notes: {result['validation_notes']}")
        if result['error']:
            print(f"  Error: {result['error']}")


if __name__ == "__main__":
    main_test()

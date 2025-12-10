"""
Screenshot-to-URL Extractor

Extracts candidate URLs from website screenshots using OCR, regex, and perceptual hashing.
Handles deduplication and confidence scoring.
"""

import os
import re
import logging
from pathlib import Path
from typing import List, Dict, Optional, Tuple
from collections import defaultdict

import cv2
import numpy as np
from PIL import Image
import pytesseract
import imagehash
from fuzzywuzzy import fuzz

logger = logging.getLogger(__name__)


class ScreenshotURLExtractor:
    """Extracts candidate URLs from website screenshots."""

    # Common domain mappings (brand name -> official domain)
    BRAND_DOMAIN_MAP = {
        "github": "github.com",
        "stack overflow": "stackoverflow.com",
        "amazon": "amazon.com",
        "google": "google.com",
        "facebook": "facebook.com",
        "twitter": "twitter.com",
        "linkedin": "linkedin.com",
        "reddit": "reddit.com",
        "wikipedia": "wikipedia.org",
        "youtube": "youtube.com",
        "medium": "medium.com",
        "dev.to": "dev.to",
        "hashnode": "hashnode.com",
        "discord": "discord.com",
        "slack": "slack.com",
    }

    # URL regex patterns
    URL_PATTERN = re.compile(r'https?://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}[^\s]*')
    DOMAIN_PATTERN = re.compile(r'(?:www\.)?[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}')

    # Supported image extensions
    SUPPORTED_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp'}

    def __init__(self, config: Optional[Dict] = None):
        """
        Initialize the extractor.

        Args:
            config: Configuration dict (optional). Can contain:
                - tesseract_cmd: Path to tesseract executable (Windows)
                - phash_threshold: Perceptual hash distance threshold for dedup (default: 10)
                - min_confidence: Minimum confidence to include candidate (default: 0.5)
        """
        self.config = config or {}
        
        # Set Tesseract path if on Windows and configured
        if "tesseract_cmd" in self.config:
            pytesseract.pytesseract.pytesseract_cmd = self.config["tesseract_cmd"]
        
        self.phash_threshold = self.config.get("phash_threshold", 10)
        self.min_confidence = self.config.get("min_confidence", 0.5)
        self.ocr_available = self._check_tesseract()

    def _check_tesseract(self) -> bool:
        """Check if Tesseract is available."""
        try:
            pytesseract.get_tesseract_version()
            logger.info("Tesseract OCR is available")
            return True
        except pytesseract.TesseractNotFoundError:
            logger.warning(
                "Tesseract not found. Install it from https://github.com/UB-Mannheim/tesseract/wiki "
                "or use 'choco install tesseract' on Windows."
            )
            return False

    def extract_from_folder(self, folder_path: str, deduplicate: bool = True) -> List[Dict]:
        """
        Extract URLs from all screenshots in a folder.

        Args:
            folder_path: Path to folder containing screenshot images
            deduplicate: If True, group similar images and process one per group

        Returns:
            List of dicts with keys: screenshot_path, candidate_url, confidence, 
            extraction_method, ocr_snippet, phash, is_duplicate, duplicate_of
        """
        folder_path = Path(folder_path)
        if not folder_path.exists():
            logger.error(f"Folder not found: {folder_path}")
            return []

        # Collect all image files
        image_files = [
            f for f in folder_path.rglob("*")
            if f.is_file() and f.suffix.lower() in self.SUPPORTED_EXTENSIONS
        ]
        logger.info(f"Found {len(image_files)} image files in {folder_path}")

        if not image_files:
            logger.warning(f"No image files found in {folder_path}")
            return []

        # Step 1: Extract candidates from all images
        all_candidates = []
        image_hashes = {}

        for img_path in image_files:
            try:
                candidates, phash = self._extract_from_image(str(img_path))
                image_hashes[str(img_path)] = phash
                
                for candidate in candidates:
                    candidate["original_screenshot_path"] = str(img_path)
                    all_candidates.append(candidate)
                
                logger.debug(f"Extracted {len(candidates)} candidates from {img_path.name}")
            except Exception as e:
                logger.error(f"Error processing {img_path}: {e}")
                continue

        # Step 2: Deduplication (optional)
        if deduplicate:
            all_candidates = self._deduplicate_by_phash(all_candidates, image_hashes)

        logger.info(f"Total candidates extracted: {len(all_candidates)}")
        return all_candidates

    def _extract_from_image(self, image_path: str) -> Tuple[List[Dict], Optional[str]]:
        """
        Extract URLs from a single image.

        Args:
            image_path: Path to image file

        Returns:
            Tuple of (list of candidates, perceptual hash)
        """
        try:
            img = Image.open(image_path)
        except Exception as e:
            logger.error(f"Cannot open image {image_path}: {e}")
            return [], None

        # Compute perceptual hash for deduplication
        try:
            phash = str(imagehash.phash(img))
        except Exception as e:
            logger.warning(f"Cannot compute phash for {image_path}: {e}")
            phash = None

        candidates = []

        # Extract text via OCR if available
        ocr_text = ""
        if self.ocr_available:
            ocr_text = self._ocr_text(img)

        # Extract URLs and domains from OCR text
        if ocr_text:
            candidates.extend(self._extract_urls_from_text(ocr_text, "ocr_full"))

            # Also try top region (address bar area)
            top_region_text = self._ocr_region(img, region="top")
            if top_region_text and top_region_text != ocr_text:
                candidates.extend(self._extract_urls_from_text(top_region_text, "ocr_top"))

        # Filter by confidence and deduplicate within this image
        candidates = self._deduplicate_candidates(candidates)
        candidates = [c for c in candidates if c["confidence"] >= self.min_confidence]

        # Add phash and screenshot info
        for candidate in candidates:
            candidate["phash"] = phash
            candidate["screenshot_path"] = image_path

        return candidates, phash

    def _ocr_text(self, img: Image.Image, preprocess: bool = True) -> str:
        """
        Extract text from image using Tesseract OCR.

        Args:
            img: PIL Image object
            preprocess: If True, apply preprocessing for better OCR

        Returns:
            Extracted text
        """
        if preprocess:
            img = self._preprocess_for_ocr(img)

        try:
            text = pytesseract.image_to_string(img, config='--psm 6')
            return text
        except Exception as e:
            logger.error(f"OCR failed: {e}")
            return ""

    def _ocr_region(self, img: Image.Image, region: str = "top") -> str:
        """
        Extract text from a specific region of the image.

        Args:
            img: PIL Image object
            region: "top" (address bar), "bottom", or "full"

        Returns:
            Extracted text
        """
        width, height = img.size

        if region == "top":
            # Top 15% of image (typical browser address bar area)
            crop_box = (0, 0, width, int(height * 0.15))
        elif region == "bottom":
            # Bottom 10% of image
            crop_box = (0, int(height * 0.90), width, height)
        else:
            crop_box = None

        if crop_box:
            img = img.crop(crop_box)

        return self._ocr_text(img, preprocess=True)

    def _preprocess_for_ocr(self, img: Image.Image) -> Image.Image:
        """
        Preprocess image for better OCR accuracy.

        Applies: grayscale, denoising, adaptive thresholding, upscaling.
        """
        # Convert to numpy array
        img_np = np.array(img)

        # Convert to grayscale if needed
        if len(img_np.shape) == 3:
            img_np = cv2.cvtColor(img_np, cv2.COLOR_RGB2GRAY)

        # Denoise
        img_np = cv2.medianBlur(img_np, 3)

        # Adaptive thresholding
        img_np = cv2.adaptiveThreshold(
            img_np, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 11, 2
        )

        # Upscale for better OCR (to ~300 DPI equivalent)
        current_dpi = 72  # typical screen DPI
        target_dpi = 300
        scale_factor = target_dpi / current_dpi
        new_size = (
            int(img_np.shape[1] * scale_factor),
            int(img_np.shape[0] * scale_factor),
        )
        img_np = cv2.resize(img_np, new_size, interpolation=cv2.INTER_CUBIC)

        return Image.fromarray(img_np)

    def _extract_urls_from_text(self, text: str, source: str) -> List[Dict]:
        """
        Extract URLs and domain-like strings from text.

        Args:
            text: Text extracted from image
            source: Source of text (e.g., "ocr_full", "ocr_top")

        Returns:
            List of candidate dicts
        """
        candidates = []

        # Find explicit URLs (https://...)
        for match in self.URL_PATTERN.finditer(text):
            url = match.group(0).strip()
            if url:
                candidates.append({
                    "candidate_url": url,
                    "confidence": 0.95,  # High confidence for explicit URLs
                    "extraction_method": f"{source}_url_regex",
                    "ocr_snippet": text[max(0, match.start() - 20):match.end() + 20],
                })

        # Find domain-like strings (example.com, www.example.org)
        for match in self.DOMAIN_PATTERN.finditer(text):
            domain = match.group(0).strip()
            
            # Skip if already captured as full URL
            if domain in text and f"https://{domain}" in text or f"http://{domain}" in text:
                continue
            
            # Skip common non-domain words
            if self._is_valid_domain(domain):
                url = f"https://{domain}" if not domain.startswith("www.") else f"https://{domain}"
                candidates.append({
                    "candidate_url": url,
                    "confidence": 0.80,  # Medium confidence for domain regex
                    "extraction_method": f"{source}_domain_regex",
                    "ocr_snippet": text[max(0, match.start() - 20):match.end() + 20],
                })

        # Try to map brand names to domains
        for line in text.split('\n'):
            for brand, domain in self.BRAND_DOMAIN_MAP.items():
                if fuzz.partial_ratio(line.lower(), brand) > 85:  # High fuzzy match
                    candidates.append({
                        "candidate_url": f"https://{domain}",
                        "confidence": 0.70,  # Lower confidence for brand mapping
                        "extraction_method": f"{source}_brand_mapping",
                        "ocr_snippet": line.strip(),
                    })
                    break

        return candidates

    def _is_valid_domain(self, domain: str) -> bool:
        """
        Check if a string is likely a valid domain.

        Filters out common false positives.
        """
        # Must have at least one dot
        if '.' not in domain:
            return False

        # Skip very common English words that happen to contain domains
        skip_words = {"com.", "org.", "net.", "io.", "be.", "my.", "it.", "is.", "am.", "as."}
        if any(domain.endswith(w) for w in skip_words):
            return False

        # Must have a valid TLD length (2-6 chars typically)
        parts = domain.split('.')
        if len(parts[-1]) < 2 or len(parts[-1]) > 6:
            return False

        return True

    def _deduplicate_candidates(self, candidates: List[Dict]) -> List[Dict]:
        """
        Remove duplicate candidates from the same image.

        Keeps the one with highest confidence.
        """
        seen = {}
        deduplicated = []

        for candidate in candidates:
            url = candidate["candidate_url"]
            if url not in seen or candidate["confidence"] > seen[url]["confidence"]:
                seen[url] = candidate
                deduplicated.append(candidate)

        return deduplicated

    def _deduplicate_by_phash(
        self, candidates: List[Dict], image_hashes: Dict[str, Optional[str]]
    ) -> List[Dict]:
        """
        Group similar images by perceptual hash and mark duplicates.

        Processes one representative per group.
        """
        # Group images by phash similarity
        hash_groups = defaultdict(list)
        phash_to_image = {}

        for img_path, phash in image_hashes.items():
            if phash is None:
                hash_groups[None].append(img_path)
                continue

            # Try to match to existing group
            found_group = False
            for existing_hash in phash_to_image:
                distance = imagehash.hex_to_hash(phash) - imagehash.hex_to_hash(existing_hash)
                if distance < self.phash_threshold:
                    hash_groups[existing_hash].append(img_path)
                    found_group = True
                    break

            if not found_group:
                hash_groups[phash].append(img_path)
                phash_to_image[phash] = img_path

        # Mark duplicates
        result = []
        for candidate in candidates:
            img_path = candidate["screenshot_path"]
            
            # Find which group this image belongs to
            group_hash = None
            for h, images in hash_groups.items():
                if img_path in images:
                    group_hash = h
                    representative = images[0]
                    break

            if representative == img_path:
                # This is the representative, keep it
                candidate["is_duplicate"] = False
                candidate["duplicate_of"] = None
                result.append(candidate)
            else:
                # This is a duplicate
                candidate["is_duplicate"] = True
                candidate["duplicate_of"] = representative
                result.append(candidate)

        return result


def main_test():
    """Simple test of the extractor."""
    import sys
    from pathlib import Path

    if len(sys.argv) < 2:
        print("Usage: python screenshot_extractor.py <folder_path>")
        sys.exit(1)

    folder_path = sys.argv[1]
    
    # Setup logging
    logging.basicConfig(level=logging.INFO)

    extractor = ScreenshotURLExtractor()
    candidates = extractor.extract_from_folder(folder_path)

    # Print results
    print(f"\nExtracted {len(candidates)} candidates:\n")
    for i, candidate in enumerate(candidates, 1):
        print(f"{i}. {candidate['candidate_url']}")
        print(f"   Method: {candidate['extraction_method']}")
        print(f"   Confidence: {candidate['confidence']:.2f}")
        print(f"   Duplicate: {candidate.get('is_duplicate', False)}")
        print()


if __name__ == "__main__":
    main_test()

#!/usr/bin/env python
"""
Extract from Screenshots

Main orchestration script for the screenshot-to-website pipeline.

Usage:
    python extract_from_screenshots.py --screenshot-folder ./screenshots [options]
    python extract_from_screenshots.py --screenshot-folder ./screenshots --stage 1  # Extract URLs only
    python extract_from_screenshots.py --screenshot-folder ./screenshots --skip-enrichment  # Extract + Validate only
    python extract_from_screenshots.py --screenshot-folder ./screenshots --resume  # Continue from last run
"""

import argparse
import asyncio
import csv
import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import yaml

from utils.screenshot_extractor import ScreenshotURLExtractor
from utils.url_validator import URLValidator
from utils.purpose_scraper import create_purpose_scraper
from utils.crawler import Crawler
from utils.llm import AbstractLLM


# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


class ScreenshotPipeline:
    """Orchestrates the screenshot extraction pipeline."""

    def __init__(self, config: Dict, output_dir: str):
        """
        Initialize the pipeline.

        Args:
            config: Configuration dict
            output_dir: Output directory for results
        """
        self.config = config
        self.run_dir = Path(output_dir) / datetime.now().strftime("%Y%m%d_%H%M%S")
        self.run_dir.mkdir(parents=True, exist_ok=True)

        # Initialize modules
        self.extractor = ScreenshotURLExtractor(config)
        self.validator = URLValidator(config)
        self.crawler = Crawler(config, str(self.run_dir))
        self.llm = AbstractLLM(config)
        self.scraper = create_purpose_scraper(self.crawler, self.llm, config)

        # Output file paths
        self.stage1_file = self.run_dir / "01_extracted_candidates.csv"
        self.stage2_file = self.run_dir / "02_validated_urls.csv"
        self.stage3_file = self.run_dir / "03_enriched_purposes.csv"
        self.stage3_xlsx = self.run_dir / "03_enriched_purposes.xlsx"
        self.stage3_jsonl = self.run_dir / "03_enriched_purposes.jsonl"

        logger.info(f"Pipeline output directory: {self.run_dir}")

    async def run(
        self,
        screenshot_folder: str,
        stage: int = 3,
        skip_validation: bool = False,
        skip_enrichment: bool = False,
    ) -> Dict:
        """
        Run the complete pipeline.

        Args:
            screenshot_folder: Folder containing screenshots
            stage: Which stage to run up to (1, 2, or 3)
            skip_validation: Skip Stage 2 (validation)
            skip_enrichment: Skip Stage 3 (enrichment)

        Returns:
            Summary dict with stats
        """
        summary = {
            "run_dir": str(self.run_dir),
            "timestamp": datetime.now().isoformat(),
            "stage": stage,
            "stats": {
                "stage1": {"extracted": 0, "unique": 0},
                "stage2": {"validated": 0, "valid_count": 0},
                "stage3": {"enriched": 0, "successful": 0},
            },
            "errors": [],
        }

        try:
            # Stage 1: Extract URLs from screenshots
            logger.info("=" * 80)
            logger.info("STAGE 1: Extract URLs from Screenshots")
            logger.info("=" * 80)
            candidates = await self._stage1_extract(screenshot_folder)
            summary["stats"]["stage1"]["extracted"] = len(candidates)
            summary["stats"]["stage1"]["unique"] = len(set(c["candidate_url"] for c in candidates))

            if stage == 1 or not candidates:
                return summary

            # Stage 2: Validate URLs
            if not skip_validation:
                logger.info("=" * 80)
                logger.info("STAGE 2: Validate URLs")
                logger.info("=" * 80)
                validated = await self._stage2_validate(candidates)
                summary["stats"]["stage2"]["validated"] = len(validated)
                summary["stats"]["stage2"]["valid_count"] = sum(
                    1 for v in validated if v.get("is_valid")
                )

                if stage == 2 or not validated:
                    return summary

                # Filter for valid URLs only
                valid_urls = [v for v in validated if v.get("is_valid")]
                logger.info(f"Proceeding with {len(valid_urls)} valid URLs to Stage 3")
                candidates_for_enrichment = valid_urls
            else:
                logger.info("Skipping Stage 2 validation")
                candidates_for_enrichment = candidates

            # Stage 3: Enrich with purpose
            if not skip_enrichment and stage >= 3:
                logger.info("=" * 80)
                logger.info("STAGE 3: Enrich with Purpose/Category")
                logger.info("=" * 80)
                enriched = await self._stage3_enrich(candidates_for_enrichment)
                summary["stats"]["stage3"]["enriched"] = len(enriched)
                summary["stats"]["stage3"]["successful"] = sum(
                    1 for e in enriched if not e.get("error")
                )

        except Exception as e:
            logger.error(f"Pipeline failed: {e}", exc_info=True)
            summary["errors"].append(str(e))

        return summary

    async def _stage1_extract(self, screenshot_folder: str) -> List[Dict]:
        """Stage 1: Extract URLs from screenshots."""
        logger.info(f"Extracting URLs from folder: {screenshot_folder}")

        candidates = self.extractor.extract_from_folder(screenshot_folder, deduplicate=True)
        logger.info(f"Extracted {len(candidates)} candidates")

        # Save to CSV
        if candidates:
            self._save_candidates_csv(candidates, self.stage1_file)
            logger.info(f"Saved candidates to {self.stage1_file}")

        return candidates

    async def _stage2_validate(self, candidates: List[Dict]) -> List[Dict]:
        """Stage 2: Validate extracted URLs."""
        logger.info(f"Validating {len(candidates)} URLs")

        validated = self.validator.validate_batch(candidates)
        logger.info(f"Validated {len(validated)} URLs")

        # Save to CSV
        if validated:
            self._save_validated_csv(validated, self.stage2_file)
            logger.info(f"Saved validation results to {self.stage2_file}")

        return validated

    async def _stage3_enrich(self, urls_data: List[Dict]) -> List[Dict]:
        """Stage 3: Enrich with purpose and category."""
        logger.info(f"Enriching {len(urls_data)} URLs with purpose/category")

        urls = [d["canonical_url"] or d["candidate_url"] for d in urls_data]
        enriched_purposes = await self.scraper.scrape_purposes_batch(
            urls,
            run_dir=str(self.run_dir),
            max_concurrent=self.config.get("concurrency", 4)
        )

        # Merge with original data
        enriched = []
        for url_data, purpose_data in zip(urls_data, enriched_purposes):
            merged = {**url_data, **purpose_data}
            enriched.append(merged)

        logger.info(f"Enriched {len(enriched)} URLs (successful: {sum(1 for e in enriched if not e.get('error'))})")

        # Save to CSV, XLSX, JSONL
        if enriched:
            self._save_enriched_csv(enriched, self.stage3_file)
            logger.info(f"Saved to CSV: {self.stage3_file}")

            try:
                self._save_enriched_xlsx(enriched, self.stage3_xlsx)
                logger.info(f"Saved to XLSX: {self.stage3_xlsx}")
            except ImportError:
                logger.warning("openpyxl not installed, skipping XLSX export")

            self._save_enriched_jsonl(enriched, self.stage3_jsonl)
            logger.info(f"Saved to JSONL: {self.stage3_jsonl}")

        return enriched

    @staticmethod
    def _save_candidates_csv(candidates: List[Dict], filepath: Path):
        """Save candidates to CSV."""
        if not candidates:
            return

        fieldnames = [
            "screenshot_path", "candidate_url", "confidence", "extraction_method",
            "ocr_snippet", "phash", "is_duplicate", "duplicate_of"
        ]

        with open(filepath, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for candidate in candidates:
                row = {k: candidate.get(k, "") for k in fieldnames}
                writer.writerow(row)

    @staticmethod
    def _save_validated_csv(validated: List[Dict], filepath: Path):
        """Save validated URLs to CSV."""
        if not validated:
            return

        fieldnames = [
            "screenshot_path", "candidate_url", "canonical_url", "http_status",
            "is_reachable", "visual_match", "visual_match_score", "is_valid",
            "validation_notes", "error"
        ]

        with open(filepath, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for row in validated:
                row_data = {k: row.get(k, "") for k in fieldnames}
                writer.writerow(row_data)

    @staticmethod
    def _save_enriched_csv(enriched: List[Dict], filepath: Path):
        """Save enriched data to CSV."""
        if not enriched:
            return

        fieldnames = [
            "url", "canonical_url", "title", "meta_description",
            "main_purpose", "category", "target_users", "key_features",
            "llm_confidence", "error"
        ]

        with open(filepath, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for row in enriched:
                row_data = {k: row.get(k, "") for k in fieldnames}
                # Convert list to string for CSV
                if isinstance(row_data["key_features"], list):
                    row_data["key_features"] = "; ".join(row_data["key_features"])
                writer.writerow(row_data)

    @staticmethod
    def _save_enriched_xlsx(enriched: List[Dict], filepath: Path):
        """Save enriched data to XLSX."""
        import openpyxl
        from openpyxl.styles import Font, PatternFill

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Enriched Websites"

        # Header
        headers = [
            "URL", "Title", "Category", "Main Purpose", "Target Users",
            "Key Features", "Confidence", "Error"
        ]
        ws.append(headers)

        # Style header
        header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
        header_font = Font(bold=True, color="FFFFFF")
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font

        # Data rows
        for row in enriched:
            key_features = "; ".join(row.get("key_features", []))
            ws.append([
                row.get("url", ""),
                row.get("title", ""),
                row.get("category", ""),
                row.get("main_purpose", ""),
                row.get("target_users", ""),
                key_features,
                row.get("llm_confidence", ""),
                row.get("error", ""),
            ])

        # Auto-adjust column widths
        for column in ws.columns:
            max_length = 0
            column_letter = column[0].column_letter
            for cell in column:
                try:
                    if len(str(cell.value)) > max_length:
                        max_length = len(str(cell.value))
                except:
                    pass
            adjusted_width = min(max_length + 2, 50)
            ws.column_dimensions[column_letter].width = adjusted_width

        wb.save(filepath)

    @staticmethod
    def _save_enriched_jsonl(enriched: List[Dict], filepath: Path):
        """Save enriched data to JSONL."""
        with open(filepath, "w", encoding="utf-8") as f:
            for row in enriched:
                f.write(json.dumps(row, default=str) + "\n")


async def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Extract websites from screenshots",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Extract URLs only (Stage 1)
  python extract_from_screenshots.py --screenshot-folder ./screenshots --stage 1

  # Extract and validate (Stage 1-2)
  python extract_from_screenshots.py --screenshot-folder ./screenshots --stage 2

  # Full pipeline (all stages)
  python extract_from_screenshots.py --screenshot-folder ./screenshots

  # Skip validation, go straight to enrichment
  python extract_from_screenshots.py --screenshot-folder ./screenshots --skip-validation
        """
    )

    parser.add_argument(
        "--screenshot-folder",
        required=True,
        help="Folder containing website screenshots"
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to config.yaml (default: config.yaml)"
    )
    parser.add_argument(
        "--output",
        default="./output-run",
        help="Output directory for results (default: ./output-run)"
    )
    parser.add_argument(
        "--stage",
        type=int,
        choices=[1, 2, 3],
        default=3,
        help="Which stage to run up to (1=extract, 2=validate, 3=enrich, default: 3)"
    )
    parser.add_argument(
        "--skip-validation",
        action="store_true",
        help="Skip Stage 2 validation"
    )
    parser.add_argument(
        "--skip-enrichment",
        action="store_true",
        help="Skip Stage 3 enrichment"
    )
    parser.add_argument(
        "--tesseract-cmd",
        help="Path to tesseract executable (Windows only, e.g., C:\\Program Files\\Tesseract-OCR\\tesseract.exe)"
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging level (default: INFO)"
    )

    args = parser.parse_args()

    # Setup logging
    logging.getLogger().setLevel(getattr(logging, args.log_level))

    # Load config
    config_path = Path(args.config)
    if config_path.exists():
        with open(config_path) as f:
            config = yaml.safe_load(f) or {}
        logger.info(f"Loaded config from {config_path}")
    else:
        config = {}
        logger.warning(f"Config file not found: {config_path}, using defaults")

    # Override config with CLI args
    if args.tesseract_cmd:
        config["tesseract_cmd"] = args.tesseract_cmd

    # Validate screenshot folder
    screenshot_folder = Path(args.screenshot_folder)
    if not screenshot_folder.exists():
        logger.error(f"Screenshot folder not found: {screenshot_folder}")
        sys.exit(1)

    # Create pipeline and run
    try:
        pipeline = ScreenshotPipeline(config, args.output)
        summary = await pipeline.run(
            str(screenshot_folder),
            stage=args.stage,
            skip_validation=args.skip_validation,
            skip_enrichment=args.skip_enrichment,
        )

        # Print summary
        logger.info("=" * 80)
        logger.info("PIPELINE COMPLETE")
        logger.info("=" * 80)
        logger.info(f"Run directory: {summary['run_dir']}")
        logger.info(f"Stage: {summary['stage']}")
        logger.info(f"Stage 1 extracted: {summary['stats']['stage1']['extracted']} candidates")
        if summary['stats']['stage2']['validated'] > 0:
            logger.info(f"Stage 2 validated: {summary['stats']['stage2']['valid_count']}/{summary['stats']['stage2']['validated']}")
        if summary['stats']['stage3']['enriched'] > 0:
            logger.info(f"Stage 3 enriched: {summary['stats']['stage3']['successful']}/{summary['stats']['stage3']['enriched']}")

        if summary['errors']:
            logger.warning("Errors occurred:")
            for error in summary['errors']:
                logger.warning(f"  - {error}")

    except KeyboardInterrupt:
        logger.info("Pipeline interrupted by user")
        sys.exit(1)
    except Exception as e:
        logger.error(f"Pipeline failed: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())

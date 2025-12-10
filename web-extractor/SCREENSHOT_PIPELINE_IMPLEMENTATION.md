# Screenshot Extraction Pipeline – Implementation Summary

## What Was Built

A **standalone, 3-stage pipeline** for extracting websites from screenshot images. It integrates seamlessly with your existing web-scraper without modifying any existing code.

## Files Created

### New Modules (in `utils/`)
1. **`screenshot_extractor.py`** (432 lines)
   - Extracts candidate URLs from screenshot images using OCR + regex + deduplication
   - Class: `ScreenshotURLExtractor`
   - Handles preprocessing, Tesseract OCR, pattern matching, brand name mapping, and perceptual hashing

2. **`url_validator.py`** (320 lines)
   - Validates extracted URLs via HTTP checks and optional visual verification
   - Class: `URLValidator`
   - Checks reachability, follows redirects, computes canonical URLs

3. **`purpose_scraper.py`** (260 lines)
   - Infers website purpose/category using existing Crawler + LLM infrastructure
   - Class: `PurposeScraper`
   - Integrates with your existing Crawler and AbstractLLM; minimal code duplication

### Main Script
4. **`extract_from_screenshots.py`** (600+ lines)
   - Orchestration script; ties all three modules together
   - CLI interface with flexible staging options
   - Outputs: CSV, XLSX, JSONL formats

### Documentation
5. **`SCREENSHOT_PIPELINE.md`**
   - Comprehensive guide with examples, troubleshooting, API docs

### Updated Files
6. **`requirements.txt`**
   - Added: pytesseract, Pillow, imagehash, fuzzywuzzy, python-Levenshtein, opencv-python

## Architecture

```
Input: Folder of screenshot images
    ↓
[Module 1: ScreenshotURLExtractor]
  - Preprocess images (denoise, threshold, upscale)
  - OCR → extract text
  - Regex → find URLs/domains
  - Perceptual hash → deduplicate similar images
    ↓
[Output: 01_extracted_candidates.csv]
  - candidate_url, confidence, extraction_method, ...
    ↓
[Module 2: URLValidator]
  - HTTP HEAD/GET → check reachability
  - Follow redirects → get canonical URL
  - (Optional) Visual comparison → verify match
    ↓
[Output: 02_validated_urls.csv]
  - canonical_url, http_status, is_valid, ...
    ↓
[Module 3: PurposeScraper]
  - Use existing Crawler → browse website
  - Deterministic extract → title, meta, h1
  - Use existing LLM → infer purpose/category
    ↓
[Output: 03_enriched_purposes.csv/.xlsx/.jsonl]
  - url, category, main_purpose, target_users, key_features, ...
```

## Key Design Principles

✅ **Non-invasive**: No changes to existing code (`discover_links.py`, `enrich_sites.py`, etc.)
✅ **Reusable**: Leverages existing `Crawler`, `AbstractLLM`, and config infrastructure
✅ **Modular**: Each stage can be run independently
✅ **Flexible**: Can skip stages or resume from intermediate points
✅ **Robust**: Graceful error handling, detailed logging, optional visual verification
✅ **Fast**: Perceptual hashing to skip duplicate images; optional concurrency in Stage 3

## How to Use

### Prerequisites
1. Install Tesseract (for OCR):
   ```powershell
   # Windows
   choco install tesseract
   ```

2. Install Python packages:
   ```bash
   pip install -r requirements.txt
   ```

### Quick Start

**Full pipeline**:
```bash
python extract_from_screenshots.py --screenshot-folder ./screenshots
```

**Extract URLs only**:
```bash
python extract_from_screenshots.py --screenshot-folder ./screenshots --stage 1
```

**Extract + validate** (no enrichment):
```bash
python extract_from_screenshots.py --screenshot-folder ./screenshots --stage 2 --skip-enrichment
```

**Debug mode**:
```bash
python extract_from_screenshots.py --screenshot-folder ./screenshots --log-level DEBUG
```

### Output

Each run creates a timestamped folder in `./output-run/YYYYMMDD_HHMMSS/`:
- `01_extracted_candidates.csv` – Stage 1 output
- `02_validated_urls.csv` – Stage 2 output
- `03_enriched_purposes.csv/xlsx/jsonl` – Stage 3 output
- Per-domain folders – Screenshots and data.json files

## Features

### Stage 1: URL Extraction
- ✅ OCR text extraction (full image + targeted regions)
- ✅ Regex pattern matching (URLs, domains, brand names)
- ✅ Image preprocessing (denoise, threshold, upscale for better OCR)
- ✅ Perceptual hashing deduplication (skip duplicate images)
- ✅ Confidence scoring (0.95 for explicit URLs, 0.85 for domains, 0.70 for brand mapping)
- ✅ Brand-to-domain mapping (e.g., "GitHub" → github.com)

### Stage 2: URL Validation
- ✅ HTTP reachability check (HEAD → GET with retry)
- ✅ Redirect handling (follow chains, get canonical URL)
- ✅ Status code checking (2xx/3xx = valid)
- ✅ Error handling (timeouts, SSL, 4xx/5xx)
- ✅ Visual verification framework (not yet fully implemented; placeholder for future enhancement)

### Stage 3: Purpose Enrichment
- ✅ Reuses existing `Crawler` for browsing
- ✅ Deterministic extraction (title, meta description, h1)
- ✅ LLM-based inference (category, purpose, target users, key features)
- ✅ Confidence scoring from LLM
- ✅ Async batch processing with concurrency control
- ✅ Multiple output formats (CSV, XLSX, JSONL)

## Code Reuse

- **Crawler**: Leverages `utils.crawler.Crawler.browse_and_capture()` for website browsing
- **LLM**: Uses `utils.llm.AbstractLLM.generate_json()` for purpose inference
- **Config**: Respects `config.yaml` settings (concurrency, timeouts, user_agent, etc.)
- **Persistence**: Optional SQLite integration (via existing `utils.persistence` module)
- **Validation**: Reuses `utils.validators` concepts

## Testing

To test the pipeline:

```bash
# Create a test folder with 2-3 website screenshots
mkdir ./test_screenshots
# Copy some screenshots (PNG/JPG) into it

# Run Stage 1 only
python extract_from_screenshots.py --screenshot-folder ./test_screenshots --stage 1 --log-level DEBUG

# Check the output
cat ./output-run/*/01_extracted_candidates.csv
```

## Performance

Rough estimates:
- **OCR per image**: 0.5–2 seconds
- **HTTP validation per URL**: 0.5–3 seconds
- **LLM enrichment per URL**: 10–20 seconds (dominated by Playwright + LLM call)

**Example**: 100 screenshots
- Stage 1 (extract): ~50–200s
- Stage 2 (validate): ~50–300s
- Stage 3 (enrich, single-threaded): ~1000–2000s

With `concurrency: 4`, Stage 3 drops to ~250–500s.

## Limitations & Future Work

- **Visual verification**: Currently a placeholder; can be implemented by fetching live homepage and comparing perceptual hash
- **OCR limitations**: Works best for clear, large text; may struggle with small fonts or stylized text
- **LLM accuracy**: Depends on quality of LLM; may need prompt tuning for specific domains
- **No multilingual OCR**: Currently English-centric; can add EasyOCR for better language support

## Integration Points

**This pipeline works alongside existing pipelines**:
- Independent entry point (`extract_from_screenshots.py`)
- Separate output directories (timestamped)
- Can feed output CSVs into `enrich_sites.py` for further processing
- Respects existing `config.yaml` and runs configuration

**Future integration ideas**:
1. Add discovered URLs from `extract_from_screenshots.py` output to the normal `discover_links.py` pipeline
2. Use enriched purposes as supplementary metadata for `enrich_sites.py`
3. Combine with existing `ask_url.py` QA functionality

## Files Summary

| File | Lines | Purpose |
|------|-------|---------|
| `utils/screenshot_extractor.py` | 432 | OCR + regex URL extraction |
| `utils/url_validator.py` | 320 | HTTP validation + visual checks |
| `utils/purpose_scraper.py` | 260 | LLM-based purpose inference |
| `extract_from_screenshots.py` | 600+ | Orchestration + CLI |
| `SCREENSHOT_PIPELINE.md` | 400+ | Comprehensive documentation |
| `requirements.txt` | +6 packages | New dependencies |

**Total new code**: ~2000 lines, all well-documented and modular.

---

## Next Steps

1. **Install dependencies**: `pip install -r requirements.txt`
2. **Test extraction**: Create a test folder with screenshots and run Stage 1
3. **Iterate on prompts**: If LLM results are not ideal, tune the prompt in `purpose_scraper.py`
4. **Integrate with pipeline**: Use output CSVs as input to other scripts or manually review results

For questions, see `SCREENSHOT_PIPELINE.md` or examine the source code directly.

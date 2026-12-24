# Technical documentation

This document describes the detector, which the gateway builds on. For the gateway, see [GATEWAY.md](GATEWAY.md).

As of doc-guard 2.2.0, rules 2026-12-24d

## 1. Overview

doc-guard compares what is stored in a file with what a person sees. Text that only a machine reads is a finding,
even if it contains no instruction. The program also looks for instructions aimed at an AI.

```
Web interface (web.py) ─┐
                        ├─> engine.scan_file() ──> separate process: worker.py
Command line ───────────┘          ^                        │
(__main__.py)                      │              scanners/pdf | docx | image
                                   │                        │
                                   │              ocr, content, unicode_, origin
                                   │                        │
                       report.html() <── result.json <── policy.decide()
```

Steps for one file:

1. `engine.py` checks the size, calculates the SHA-256 checksum and creates a temporary folder.
2. `worker.py` runs as a separate process. It detects the file type from the content, not from the extension, and calls the matching scanner.
3. The scanner returns a `ScanResult` with findings, errors, visible text and points that were not scanned.
4. `policy.py` rates the findings and determines the status.
5. `report.py` turns this into a self-contained HTML file. The temporary folder is deleted.

## 2. Modules

| File | Task |
|---|---|
| `engine.py` | Only entry point: `scan_file(path, name=None, timeout=900) -> (dict, html)` |
| `worker.py` | Scans exactly one file, writes `result.json` |
| `model.py` | `Finding`, `ScanResult`, `NotScannable`, kinds of findings |
| `policy.py` | Decision matrix |
| `content.py` | Rules for AI instructions (English, German) |
| `limits.py` | All limits and thresholds |
| `ocr.py` | Text recognition, faint text, comparison of text layer and image |
| `origin.py` | Origin details of images |
| `scanners/pdf.py` | PDF: visibility, OCR comparison, structure |
| `scanners/docx.py` | DOCX: effective formatting, side content, images |
| `scanners/image.py` | Image files and images from DOCX |
| `scanners/unicode_.py` | Invisible and direction-changing characters |
| `report.py` | HTML report |
| `web.py`, `static/` | Local web interface |
| `cage.py` | Limits of the scan process |
| `selftest.py` | Self-test for new computers |
| `gateway/` | Gateway, see GATEWAY.md |

## 3. Data model

`Finding`: `kind`, `technique`, `where`, `text`, `chars` (letters and digits), `page`, `boxes` (fractions of the page: x0, y0, x1, y1),
`signals` (text rules that matched), `severity`.

`ScanResult`: `findings`, `errors`, `visible_text`, `pages`, `page_images`, `not_covered`.

The JSON report contains these fields as well as `file`, `size`, `sha256`, `scanned_at`, `version`, `rules_version`, `duration_s`, `status`,
`level` and `label`.

## 4. Decision matrix

| Kind of finding | Meaning | Level |
|---|---|---|
| `hidden_text` | Invisible to people | **high** with an AI instruction, **medium** from 10 characters in the document, otherwise note |
| `invisible_characters` | Invisible Unicode characters | **high** with an AI instruction, **medium** from 10 characters, otherwise note |
| `visible_ai_instruction` | Visible, aimed at an AI | **medium** |
| `side_content` | Metadata, comments, QR codes, appended data | **high** with an AI instruction, otherwise note |
| `unverifiable` | Present but cannot be scanned | unchecked |
| `info`, `origin` | Details without an effect | info |

The status follows in this order:

1. Level high or medium: `quarantine`
2. Errors or "unchecked": `not_scannable`
3. Note: `note`
4. Otherwise: `cleared`

The 10 characters count across the whole document, so splitting text into small pieces does not help.

## 5. PDF scan

**Render difference.** Every page is rendered twice at 144 dpi: with and without text objects. A character counts as visible if the
pixels in its box change towards its own colour (minimum contrast 24 of 255) and enough of it can be seen. The same method therefore catches
white, transparent, covered, clipped and switched-off text. There are separate checks for text outside the page,
print below 2.5 pt and text beneath other text.

**OCR comparison.** Every page is read at 200 dpi and compared with the text layer word by word:

- Visible print that is stored differently from how it looks is reported. This catches manipulated character mappings.
- The invisible text layer of a scan must match the image. Text on a blank area or with different wording is a finding.
- Slanted and vertical words are compared again after rotating the image accordingly, with at most 4 rotations per page.
- Runs of 3 or more differing words with at least 10 characters in total are reported. Single deviations count as misreadings.

**Structure.** Metadata, annotations, form fields, attachments and JavaScript via pikepdf.

## 6. DOCX scan

The scanner reads the OOXML directly and determines the effective formatting of every text run from defaults, styles and direct
settings. It reports hidden text, font colour same as background, micro print, squeezed print, lines with almost no height,
text boxes outside the page and differing fallback text. It also covers comments, deleted text, alternative texts, metadata, macros
and embedded files. Embedded raster images go through the image scan.

The document is not rendered. Text beneath an image or a shape is therefore not noticed.

## 7. Image scan

| Check | Method |
|---|---|
| Visible text | OCR, then text rules |
| Faint text | Estimate the background, amplify deviations, read again |
| Transparent areas | Read the image without transparency and on a black background |
| Downscaling trick | Downscale by 2, 3, 4 and to 2048, 1568, 1024, 768 and 512 pixels (long side), each with several methods, and compare with fair averaging. In addition, a search for scattered pixels that does not depend on the target size |
| QR codes and barcodes | zxing-cpp |
| Metadata | EXIF, XMP, PNG text fields, JPEG comments, private blocks |
| Appended data | Everything after the end of the image (JPEG, PNG, WEBP, BMP) |

Multi-page TIFF and animated GIF files are scanned up to 50 frames. HEIC and AVIF are not supported.

**Origin** (`origin.py`), without an effect on the status: C2PA record, source stated in the metadata, traces of generators and
image editing, camera, GPS and a differing thumbnail. For C2PA, the scan checks whether the signature and the image match. The issuer is
not checked against a trust list.

## 8. Text recognition

doc-guard uses the OCR built into Windows (`Windows.Media.Ocr`). German is preferred because it also reads English, then English, then the language of the user profile.
The engine provides no confidence value. Two values replace it:

- `quality()`: share of characters in words that look like language. Threshold 0.75.
- `agreement()`: agreement with a second reading at 1.25 times the size. Threshold 0.8.

If the result is poor, `read()` reads again: at a different size, denoised and rotated by 90, 180 and 270 degrees.

Without OCR, scans and images count as "not scannable". For another operating system, `_engine()` and `_recognize()` in `ocr.py` have to be replaced.

## 9. Web interface

It serves the program's own pages and is not a public API.

| Request | Purpose | Token |
|---|---|---|
| `GET /` | Interface | no |
| `GET /api/jobs` | List of scans | yes |
| `POST /api/jobs` | Upload a file (field `file`), answer 202 with `id` | yes |
| `DELETE /api/jobs/{id}` | Delete a report, 409 during the scan | yes |
| `GET /report/{id}` | HTML report | no |
| `GET /report/{id}/json` | JSON report | no |

The token is part of the page, is generated anew at every start and is sent as the header `X-Token`. Reports can only be reached through their random
128-bit ID. Two scans run at the same time.

Storage per scan: `data/<id>/` with `job.json`, `report.json` and `report.html`. `DOCGUARD_DATA` changes the folder.

## 10. Command line

`python -m docguard scan <file or folder> ... [--out reports]`

| Exit code | Meaning |
|---|---|
| 0 | Everything cleared, including with a note |
| 1 | At least one file in quarantine |
| 2 | At least one file not scannable, no matching files found or wrong usage |

`python -m docguard web [--port 8783] [--no-browser]`

## 11. Security

**In place**

- A separate process per file with a time limit of 15 minutes, a 4 GB memory limit (Windows) and a network block at the Python level
- Limits: 50 MB per file, 300 PDF pages, 250 MB unpacked, 5000 ZIP entries, 60 million pixels
- XML without external entities and without network access
- The report escapes all content, allows no JavaScript and is served in isolation (CSP, `sandbox`)
- Web service on 127.0.0.1 only, with a host name check and a token against other websites
- Uploaded copies are deleted after the scan

**Open**

- The scan process has the rights of the user and does not run in a container.
- The detector has no users, roles or logs, unlike the gateway. Anyone signed in to the computer can read the reports.
- Reports are stored unencrypted on the disk and are not deleted automatically.

## 12. Known gaps

- If only a single word or a number differs from the image, this is not reported.
- Handwriting and very small print in images are not read reliably.
- Paraphrased instructions and languages other than English and German can get around the text rules.
- DOCX without image comparison, EMF and WMF images without a text scan.
- Embedded files and PDF attachments are reported but not scanned.
- Images in PDFs are scanned as part of the rendered page. The downscaling trick, transparency and metadata of single PDF images are not covered.
- No check for steganography and no detection of AI images or manipulation from the image content.

## 13. Tests

| File | Content |
|---|---|
| `tests/test_engine.py` | 77 generated PDF and DOCX files, text rules, Unicode, time limit, report |
| `tests/test_image.py` | 46 generated images, origin, no network access with C2PA |
| `tests/test_web.py` | Workflow, access protection, size limit |
| `tests/test_gateway.py` | Permissions, states, attempts to bypass it, encryption, the whole way to the MCP client |
| `tests/test_deployment.py` | Operation behind an HTTPS proxy with a path, MCP from another computer, self-test |
| `tests/test_admin.py` | Portal sign-in, options, overview, bulk actions, text check, CSV |

Last run on 24 December 2026 on Windows 10 with German text recognition: all 103 tests passed.

| Test files | Attacks | Harmless | Not scannable |
|---|---|---|---|
| PDF and DOCX | 47 of 47 detected | 22 of 22 cleared | 8 of 8 |
| Images | 20 of 20 detected | 21 of 21 cleared | 5 of 5 |

Most test files are in English, five are in German. The German edition runs the same checks with German files.
The false positive rate on real applications and proposals has not been measured.

## 14. Dependencies

| Package | Purpose |
|---|---|
| pypdfium2, pikepdf | Render PDF and read its structure |
| lxml | Read DOCX |
| numpy, pillow | Image processing |
| fastapi, uvicorn, python-multipart | Web interface |
| zxing-cpp | QR codes and barcodes |
| c2pa-python | Provenance records |
| winrt-* | Windows OCR |
| cryptography, pywin32 | Gateway: encryption, Windows DPAPI |
| mcp | Gateway: MCP server |

Fixed versions are in `requirements.txt`, test packages in `requirements-dev.txt`.

## 15. Extending

**New file format:** create a module in `scanners/` with `scan(path, image_dir) -> ScanResult`, add the detection in `worker.py`, enter the extension in
`docguard/__init__.py`, `static/index.html` and `static/app.js`, and add test files.

**New text rule:** add a pattern in `content.py`, plus one match and one harmless sentence in `test_rules_match` and
`test_rules_stay_silent`.

**New kind of finding:** constant in `model.py`, rating in `policy.py`, name in `report.py`.

**Gateway:** it builds on `scan_file()`. Only `visible_text` of released documents goes to an AI, never the report.

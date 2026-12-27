# Parser Baseline Benchmark

Measured on local CPU (Linux, Python 3.12.16) against the committed synthetic corpus (`datasets/manifest.json`, seed `42`).

| Parser Adapter | License | Corpus Subset | Docs | Pages | Text Blocks Extracted | Elapsed (s) | Throughput (pages/s) | Notes |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `PyPdfiumFastParser` | Apache-2.0 | Digital invoices + multi-page invoices + financial statements | 42 | 86 | 2,913 | 0.464 | **185.2** | Sub-second CPU fast path with normalized top-left bboxes; delegates complex tables/OCR to `DoclingParser`. |
| `DoclingParser` | MIT | Complex tables, scans, Office docs | — | — | — | — | *Run via `--extra parsing` or Colab GPU notebook* | Lazy-loaded; contract-verified with injectable converter stub in CI. |

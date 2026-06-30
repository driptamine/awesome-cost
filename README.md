# awesome-cost

Tools and cost analysis for processing CommonCrawl data at scale — from a single crawl (3B pages) to web-scale (100B URLs).

## Contents

| File | Description |
|---|---|
| [`commoncrawl_crawler.py`](commoncrawl_crawler.py) | CLI tool: query CC index, bulk download WARC/WAT/WET, local offline processing |
| [`webcrawling-and-storage.md`](webcrawling-and-storage.md) | Infrastructure cost analysis — Elasticsearch + ClickHouse on spot/dedicated instances |
| [`requirements.txt`](requirements.txt) | Python dependencies |
| [`proxies.txt`](proxies.txt) | Proxy list template for rotation |

## Quickstart

```bash
pip install -r requirements.txt

# Query a domain
python commoncrawl_crawler.py --domain example.com --limit 10

# Bulk download WET files
python commoncrawl_crawler.py --download-warcs --file-type wet --outdir ./wet --max-files 5

# Process locally by domain (offline, no API calls)
python commoncrawl_crawler.py --process --input-dir ./wet --domain example.com --output pages.jsonl
```

See [`webcrawling-and-storage.md`](webcrawling-and-storage.md) for the full cost breakdown across three scenarios:
- **Single crawl MVP** (~3B pages): ~$4,740/mo on spot
- **Multi-crawl growth** (~30B pages): ~$15,220/mo on spot
- **Full CC index** (~100B URLs): ~$29,520/mo on spot

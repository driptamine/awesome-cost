"""
CommonCrawl Crawler — query the CommonCrawl index and download WARC/WAT/WET data in bulk.

Usage:
    python commoncrawl_crawler.py --domain example.com
    python commoncrawl_crawler --url "https://example.com/foo" --download
    python commoncrawl_crawler --list-indexes
    python commoncrawl_crawler --list-warcs
    python commoncrawl_crawler --list-warcs --file-type wet
    python commoncrawl_crawler --download-warcs --max-files 5 --outdir ./warcs
    python commoncrawl_crawler --index CC-MAIN-2024-38 --download-warcs
    python commoncrawl_crawler --proxy "http://user:pass@1.2.3.4:8080" --domain example.com
    python commoncrawl_crawler --proxy-file proxies.txt --domain example.com --download
"""

import argparse
import json
import logging
import os
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import cycle
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("cc_crawler")

CC_BASE = "https://index.commoncrawl.org"
DATA_BASE = "https://data.commoncrawl.org"


# ---------------------------------------------------------------------------
#  Proxy rotator
# ---------------------------------------------------------------------------

class ProxyRotator:
    def __init__(self, proxies: list[str] | None = None):
        self._proxies = proxies or []
        self._lock = threading.Lock()
        self._iterator: Iterator[str] | None = None
        if self._proxies:
            self._iterator = cycle(self._proxies)
            log.info("Proxy rotator loaded %d proxies", len(self._proxies))

    @property
    def active(self) -> bool:
        return len(self._proxies) > 0

    def get(self) -> dict[str, str] | None:
        if not self.active:
            return None
        with self._lock:
            proxy = next(self._iterator)
        return {"http": proxy, "https": proxy}

    @staticmethod
    def from_file(path: str) -> "ProxyRotator":
        proxies = []
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    proxies.append(line)
        if not proxies:
            log.error("No proxies found in %s", path)
            sys.exit(1)
        return ProxyRotator(proxies)


# ---------------------------------------------------------------------------
#  Session factory
# ---------------------------------------------------------------------------

def build_session(rotator: ProxyRotator | None = None) -> requests.Session:
    s = requests.Session()
    retries = Retry(total=2, backoff_factor=1, status_forcelist=[429, 500, 502, 503])
    s.mount("https://", HTTPAdapter(max_retries=retries))

    if rotator and rotator.active:
        proxy = rotator.get()
        if proxy:
            s.proxies.update(proxy)

    return s


def request_with_rotation(method: str, url: str, rotator: ProxyRotator | None,
                          session: requests.Session | None = None,
                          **kwargs) -> requests.Response:
    s = session or build_session(rotator)
    last_exc = None

    for attempt in range(3 if (rotator and rotator.active) else 1):
        try:
            if rotator and rotator.active and attempt > 0:
                proxy = rotator.get()
                if proxy:
                    s.proxies.update(proxy)
                    log.debug("Rotated proxy (attempt %d)", attempt + 1)

            return s.request(method, url, **kwargs)
        except (requests.ConnectionError, requests.Timeout,
                requests.HTTPError) as e:
            last_exc = e
            log.warning("Proxy failed (attempt %d/%d): %s",
                        attempt + 1, 3, e)
            if not (rotator and rotator.active):
                raise

    raise last_exc


# ---------------------------------------------------------------------------
#  Index helpers
# ---------------------------------------------------------------------------

def list_indexes(session: requests.Session) -> list[dict[str, Any]]:
    resp = session.get(f"{CC_BASE}/collinfo.json", timeout=30)
    resp.raise_for_status()
    return resp.json()


def resolve_index(session: requests.Session, name_hint: str | None) -> str:
    indexes = list_indexes(session)
    if name_hint:
        ids = [i["id"] for i in indexes if name_hint.lower() in i["id"].lower()]
        if not ids:
            log.error("No index found matching '%s'. Available: %s",
                      name_hint, [i["id"] for i in indexes[:10]])
            sys.exit(1)
        return ids[0]
    return indexes[0]["id"]


def query_index(session: requests.Session, index: str,
                url: str | None = None, domain: str | None = None,
                limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    params: dict[str, str | int] = {
        "output": "json",
        "limit": min(limit, 10000),
        "offset": offset,
    }
    if url:
        params["url"] = url
    if domain:
        params["domain"] = domain

    resp = session.get(f"{CC_BASE}/{index}-index", params=params, timeout=60)
    resp.raise_for_status()
    results = []
    for line in resp.iter_lines(decode_unicode=True):
        if line:
            results.append(json.loads(line))
    return results


def count_index(session: requests.Session, index: str,
                url: str | None = None, domain: str | None = None) -> int:
    params: dict[str, str | int] = {"output": "json", "showNumPages": True}
    if url:
        params["url"] = url
    if domain:
        params["domain"] = domain
    resp = session.get(f"{CC_BASE}/{index}-index", params=params, timeout=30)
    resp.raise_for_status()
    return resp.json().get("pages", 0)


# ---------------------------------------------------------------------------
#  WARC fetching
# ---------------------------------------------------------------------------

def fetch_warc_record(offset: int, length: int, filename: str,
                      rotator: ProxyRotator | None) -> bytes | None:
    headers = {"Range": f"bytes={offset}-{offset + length - 1}"}
    url = f"{DATA_BASE}/{filename}"
    try:
        session = build_session(rotator)
        if rotator and rotator.active:
            resp = request_with_rotation("GET", url, rotator, headers=headers,
                                         timeout=30)
        else:
            resp = session.get(url, headers=headers, timeout=30)
        resp.raise_for_status()
        return resp.content
    except requests.RequestException as e:
        log.warning("Failed to fetch WARC record %s: %s", filename, e)
        return None


def parse_warc_record(raw: bytes) -> dict[str, Any]:
    text = raw.decode("utf-8", errors="replace")
    headers: dict[str, str] = {}
    body_start = 0
    lines = text.split("\r\n")
    for i, line in enumerate(lines):
        if line == "":
            body_start = i + 1
            break
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip()] = v.strip()
    body = "\r\n".join(lines[body_start:])
    return {"headers": headers, "body": body, "raw_length": len(raw)}


def download_page(record: dict[str, Any],
                  rotator: ProxyRotator | None) -> dict[str, Any] | None:
    offset = int(record.get("offset", 0))
    length = int(record.get("length", 0))
    filename = record.get("filename", "")

    raw = fetch_warc_record(offset, length, filename, rotator)
    if raw is None:
        return None

    parsed = parse_warc_record(raw)
    body = parsed["body"]
    http_header_end = body.find("\r\n\r\n")
    if http_header_end != -1:
        body = body[http_header_end + 4:]

    return {
        "url": record.get("url"),
        "timestamp": record.get("timestamp"),
        "status": record.get("status"),
        "content": body,
        "warc_headers": parsed["headers"],
    }


def download_pages(records: list[dict[str, Any]], max_workers: int = 8,
                   rotator: ProxyRotator | None = None) -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        fut_map = {
            pool.submit(download_page, r, rotator): r
            for r in records
        }
        for fut in as_completed(fut_map):
            result = fut.result()
            if result:
                pages.append(result)
    pages.sort(key=lambda p: p.get("timestamp", ""))
    return pages


# ---------------------------------------------------------------------------
#  Bulk WARC/WAT/WET download
# ---------------------------------------------------------------------------

CC_DATA = "https://data.commoncrawl.org"


def list_warc_paths(session: requests.Session, index: str,
                    file_type: str = "warc") -> list[str]:
    """List all file paths for a given crawl and file type."""
    if file_type not in ("warc", "wat", "wet"):
        log.error("file_type must be one of: warc, wat, wet")
        sys.exit(1)

    suffix = f"{file_type}.paths.gz"
    url = f"{CC_DATA}/crawl-data/{index}/{suffix}"
    log.info("Fetching %s", url)
    resp = session.get(url, timeout=60)
    resp.raise_for_status()

    import gzip
    import io
    buf = io.BytesIO(resp.content)
    with gzip.GzipFile(fileobj=buf) as f:
        text = f.read().decode()

    paths = [line.strip() for line in text.splitlines() if line.strip()]
    log.info("Found %d %s paths for %s", len(paths), file_type, index)
    return paths


def download_bulk_file(session: requests.Session, remote_path: str,
                       dest: str, rotator: ProxyRotator | None = None,
                       chunk_size: int = 8 * 1024 * 1024) -> bool:
    """Download a single WARC/WAT/WET file, streaming to disk."""
    url = f"{CC_DATA}/{remote_path}"
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)

    if os.path.exists(dest):
        existing = os.path.getsize(dest)
        log.info("Skipping %s (already exists, %d MB)", dest, existing // 1024 // 1024)
        return True

    try:
        s = build_session(rotator)
        resp = s.get(url, stream=True, timeout=30)
        resp.raise_for_status()

        total = int(resp.headers.get("Content-Length", 0))
        log.info("Downloading %s (%d MB)...", remote_path.split("/")[-1], total // 1024 // 1024)

        downloaded = 0
        with open(dest, "wb") as f:
            for chunk in resp.iter_content(chunk_size):
                f.write(chunk)
                downloaded += len(chunk)
                if total:
                    pct = downloaded / total * 100
                    log.debug("  %s: %.1f%%", dest, pct)
        log.info("Saved %s", dest)
        return True
    except requests.RequestException as e:
        log.warning("Failed to download %s: %s", remote_path, e)
        if os.path.exists(dest):
            os.remove(dest)
        return False


def download_bulk(session: requests.Session, paths: list[str],
                  outdir: str, max_files: int = 0,
                  workers: int = 4, rotator: ProxyRotator | None = None) -> int:
    """Download multiple WARC/WAT/WET files in parallel."""
    os.makedirs(outdir, exist_ok=True)
    to_download = paths[:max_files] if max_files > 0 else paths
    success = 0

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for path in to_download:
            fname = os.path.basename(path)
            dest = os.path.join(outdir, fname)
            fut = pool.submit(download_bulk_file, session, path, dest, rotator)
            futures[fut] = fname

        for fut in as_completed(futures):
            if fut.result():
                success += 1

    log.info("Downloaded %d/%d files to %s", success, len(to_download), outdir)
    return success


# ---------------------------------------------------------------------------
#  Local WARC/WET processing (offline extraction)
# ---------------------------------------------------------------------------

import gzip
import io
import re


def process_wet_file(filepath: str, domain: str | None = None,
                     url_pattern: str | None = None) -> list[dict[str, Any]]:
    """Extract records from a local WET (gzipped WARC with extracted text) file.

    No API calls — purely local.
    """
    results: list[dict[str, Any]] = []

    open_func = gzip.open if filepath.endswith(".gz") else open
    mode = "rt" if filepath.endswith(".gz") else "r"

    with open_func(filepath, mode, encoding="utf-8", errors="replace") as f:
        record: dict[str, Any] = {}
        body_lines: list[str] = []
        in_headers = True

        for line in f:
            line_r = line.rstrip("\r\n")

            if line_r == "WARC/1.0" or (line_r == "" and record and in_headers):
                continue

            if line_r == "" and in_headers and record:
                in_headers = False
                continue

            if line_r == "" and not in_headers:
                if record:
                    record["body"] = "\n".join(body_lines).strip()
                    if _matches(record, domain, url_pattern):
                        results.append(record)
                record = {}
                body_lines = []
                in_headers = True
                continue

            if in_headers and ":" in line_r:
                k, v = line_r.split(":", 1)
                record[k.strip()] = v.strip()
            elif not in_headers:
                body_lines.append(line_r)

        if record:
            record["body"] = "\n".join(body_lines).strip()
            if _matches(record, domain, url_pattern):
                results.append(record)

    return results


def process_warc_file(filepath: str, domain: str | None = None,
                      url_pattern: str | None = None) -> list[dict[str, Any]]:
    """Extract response records from a raw WARC file (may be gzipped)."""
    results: list[dict[str, Any]] = []
    raw = _read_raw(filepath)

    for record_bytes in _split_warc_records(raw):
        try:
            text = record_bytes.decode("utf-8", errors="replace")
        except Exception:
            continue

        headers: dict[str, str] = {}
        body = ""
        lines = text.split("\r\n")
        blank_idx = -1

        for i, line in enumerate(lines):
            if line == "":
                blank_idx = i
                break
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip()] = v.strip()

        if blank_idx >= 0:
            body = "\r\n".join(lines[blank_idx + 1:])

        if not headers.get("WARC-Type") == "response":
            continue

        # Strip HTTP response headers from body
        http_end = body.find("\r\n\r\n")
        if http_end != -1:
            body = body[http_end + 4:]

        record = {**headers, "body": body.strip()}
        if _matches(record, domain, url_pattern):
            results.append(record)

    return results


def _read_raw(filepath: str) -> bytes:
    if filepath.endswith(".gz"):
        with gzip.open(filepath, "rb") as f:
            return f.read()
    with open(filepath, "rb") as f:
        return f.read()


def _split_warc_records(raw: bytes) -> list[bytes]:
    records: list[bytes] = []
    start = 0
    while True:
        idx = raw.find(b"WARC/1.0\r\n", start)
        if idx < 0:
            idx = raw.find(b"WARC/1.0\n", start)
            if idx < 0:
                if raw[start:].strip():
                    records.append(raw[start:])
                break
        if idx > start and raw[start:idx].strip():
            records.append(raw[start:idx])
        start = idx
        # find double CRLF or end
        end = raw.find(b"\r\n\r\n\r\n", start)
        if end < 0:
            end = raw.find(b"\n\n\n", start)
            if end < 0:
                records.append(raw[start:])
                break
            end += 3
        else:
            end += 6
        records.append(raw[start:end])
        start = end
    return records


def _matches(record: dict[str, Any], domain: str | None,
             url_pattern: str | None) -> bool:
    target_url = record.get("WARC-Target-URI", record.get("url", ""))
    if domain:
        parsed = re.match(r"https?://([^:/]+)", target_url)
        if parsed:
            record_domain = parsed.group(1).lower()
            if domain.lower() not in record_domain:
                return False
    if url_pattern:
        if not re.search(url_pattern, target_url, re.IGNORECASE):
            return False
    return True


def process_directory(indir: str, domain: str | None = None,
                      url_pattern: str | None = None,
                      file_type: str = "wet") -> list[dict[str, Any]]:
    """Process all WET/WARC files in a directory, extracting matching records."""
    results: list[dict[str, Any]] = []
    files = sorted(os.listdir(indir))
    processor = process_wet_file if file_type == "wet" else process_warc_file

    for fname in files:
        fpath = os.path.join(indir, fname)
        if not os.path.isfile(fpath):
            continue
        if file_type == "wet" and not (fname.endswith(".wet.gz") or fname.endswith(".wet")):
            continue
        if file_type == "warc" and not (fname.endswith(".warc.gz") or fname.endswith(".warc")):
            continue

        log.info("Processing %s (%d records so far)...", fname, len(results))
        try:
            records = processor(fpath, domain=domain, url_pattern=url_pattern)
            results.extend(records)
            log.info("  Found %d matching records in %s", len(records), fname)
        except Exception as e:
            log.warning("  Error processing %s: %s", fname, e)

    log.info("Total matching records: %d", len(results))
    return results


# ---------------------------------------------------------------------------
#  Output helpers
# ---------------------------------------------------------------------------

def write_jsonl(path: str, items: list[dict]) -> None:
    with open(path, "w") as f:
        for item in items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    log.info("Wrote %d records to %s", len(items), path)


def write_text(pages: list[dict[str, Any]], outdir: str, prefix: str = "page") -> None:
    os.makedirs(outdir, exist_ok=True)
    for i, p in enumerate(pages):
        ts = p.get("timestamp", "unknown")
        fname = f"{prefix}_{i:04d}_{ts}.html"
        path = os.path.join(outdir, fname)
        with open(path, "w", encoding="utf-8") as f:
            f.write(p.get("content", ""))
    log.info("Saved %d pages to %s/", len(pages), outdir)


# ---------------------------------------------------------------------------
#  CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="CommonCrawl crawler")
    p.add_argument("--url", help="Specific URL to query")
    p.add_argument("--domain", help="Domain to query (e.g. example.com)")
    p.add_argument("--index", help="Index name (e.g. CC-MAIN-2024-38). Default: latest")
    p.add_argument("--limit", type=int, default=100, help="Max results (default: 100)")
    p.add_argument("--offset", type=int, default=0, help="Pagination offset")
    p.add_argument("--count", action="store_true", help="Only show estimated page count")
    p.add_argument("--download", action="store_true",
                   help="Download full WARC content for each result")
    p.add_argument("--output", help="Output JSONL file path")
    p.add_argument("--outdir", help="Directory to save downloaded pages (text format)")
    p.add_argument("--list-indexes", action="store_true", help="List available indexes and exit")
    p.add_argument("--workers", type=int, default=8, help="Threads for parallel WARC downloads")
    p.add_argument("--verbose", "-v", action="store_true", help="Debug logging")

    proxy = p.add_argument_group("proxy rotation")
    proxy.add_argument("--proxy", help="Single proxy (e.g. http://user:pass@host:port)")
    proxy.add_argument("--proxy-file", help="File with one proxy URL per line")

    bulk = p.add_argument_group("bulk download (WARC/WAT/WET)")
    bulk.add_argument("--list-warcs", action="store_true",
                      help="List all WARC file paths for the given index (use --file-type)")
    bulk.add_argument("--download-warcs", action="store_true",
                      help="Bulk download WARC/WAT/WET files")
    bulk.add_argument("--file-type", default="warc", choices=["warc", "wat", "wet"],
                      help="File type for bulk operations (default: warc)")
    bulk.add_argument("--max-files", type=int, default=0,
                      help="Max files to download (0 = all)")

    local = p.add_argument_group("local processing (offline)")
    local.add_argument("--process", action="store_true",
                       help="Process downloaded WET/WARC files locally by domain")
    local.add_argument("--input-dir", help="Directory containing downloaded WET/WARC files")
    return p


def main() -> None:
    args = build_parser().parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    rotator: ProxyRotator | None = None
    if args.proxy_file:
        rotator = ProxyRotator.from_file(args.proxy_file)
    elif args.proxy:
        rotator = ProxyRotator([args.proxy])

    session = build_session(rotator)

    if args.list_indexes:
        for idx in list_indexes(session):
            print(f"  {idx['id']:30s}  {idx.get('name', '')}")
        return

    index = resolve_index(session, args.index)
    log.info("Using index: %s", index)

    if args.list_warcs:
        paths = list_warc_paths(session, index, args.file_type)
        for p in paths:
            print(p)
        return

    if args.download_warcs:
        if not args.outdir:
            log.error("--outdir is required for --download-warcs")
            sys.exit(1)
        paths = list_warc_paths(session, index, args.file_type)
        download_bulk(session, paths, args.outdir, args.max_files,
                      workers=args.workers, rotator=rotator)
        return

    if args.process:
        if not args.input_dir:
            log.error("--input-dir is required for --process")
            sys.exit(1)
        if not args.domain and not args.url:
            log.error("--domain or --url is required for --process (filter)")
            sys.exit(1)
        pages = process_directory(args.input_dir, domain=args.domain,
                                  url_pattern=args.url,
                                  file_type=args.file_type)
        if args.output:
            write_jsonl(args.output, pages)
        else:
            for p in pages:
                print(json.dumps(p, ensure_ascii=False))
        return

    if not args.url and not args.domain:
        log.error("Provide --url and/or --domain")
        sys.exit(1)

    if args.count:
        total = count_index(session, index, url=args.url, domain=args.domain)
        print(total)
        return

    records = query_index(session, index, url=args.url, domain=args.domain,
                          limit=args.limit, offset=args.offset)
    log.info("Got %d index records", len(records))

    if not records:
        log.warning("No results found.")
        return

    if not args.download:
        for r in records:
            print(json.dumps(r, ensure_ascii=False))
        if args.output:
            write_jsonl(args.output, records)
        return

    pages = download_pages(records, max_workers=args.workers, rotator=rotator)
    log.info("Downloaded %d pages successfully", len(pages))

    if args.output:
        write_jsonl(args.output, pages)

    if args.outdir:
        write_text(pages, args.outdir)

    if not args.output:
        print(json.dumps(pages, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

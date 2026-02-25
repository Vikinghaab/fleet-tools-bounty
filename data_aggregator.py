"""
Multi-Source Data Aggregation & Normalization Pipeline

Fetches data from multiple concurrent sources (REST, CSV, WebSocket,
GraphQL, local files), normalizes to a common schema, and merges
into unified sorted output.

Bounty: Mint-Claw/fleet-tools#3
"""
import asyncio
import csv
import io
import json
import logging
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import httpx
    HAS_HTTPX = True
except ImportError:
    HAS_HTTPX = False

try:
    import websockets
    HAS_WS = True
except ImportError:
    HAS_WS = False

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
logger = logging.getLogger("data_aggregator")


# --- Config ---

@dataclass
class SourceConfig:
    id: str
    type: str  # rest, csv, websocket, graphql, file
    url: str = ""
    path: str = ""
    headers: dict = field(default_factory=dict)
    query: str = ""  # GraphQL query
    timeout: int = 10
    retries: int = 2
    backoff_base: float = 2.0
    # Field mapping: source_field -> normalized_field
    field_map: dict = field(default_factory=dict)
    # For incremental updates
    since_field: str = ""  # Field to use for "since" filtering
    since_value: str = ""  # Last known value


@dataclass
class PipelineConfig:
    sources: list[SourceConfig]
    output_path: str = "output.json"
    sort_by: str = "timestamp"
    deduplicate_by: str = "id"  # Field for deduplication
    max_concurrency: int = 10


def load_config(path: str) -> PipelineConfig:
    """Load pipeline config from JSON/YAML."""
    p = Path(path)
    data = json.loads(p.read_text())

    sources = []
    for s in data.get("sources", []):
        sources.append(SourceConfig(
            id=s["id"],
            type=s["type"],
            url=s.get("url", ""),
            path=s.get("path", ""),
            headers=s.get("headers", {}),
            query=s.get("query", ""),
            timeout=s.get("timeout", 10),
            retries=s.get("retries", 2),
            backoff_base=s.get("backoff_base", 2.0),
            field_map=s.get("field_map", {}),
            since_field=s.get("since_field", ""),
            since_value=s.get("since_value", ""),
        ))

    return PipelineConfig(
        sources=sources,
        output_path=data.get("output_path", "output.json"),
        sort_by=data.get("sort_by", "timestamp"),
        deduplicate_by=data.get("deduplicate_by", "id"),
        max_concurrency=data.get("max_concurrency", 10),
    )


# --- Fetchers ---

async def fetch_rest(source: SourceConfig) -> list[dict]:
    """Fetch from a REST API endpoint."""
    if not HAS_HTTPX:
        raise ImportError("httpx required: pip install httpx")

    async with httpx.AsyncClient(timeout=source.timeout) as client:
        resp = await client.get(source.url, headers=source.headers)
        resp.raise_for_status()
        data = resp.json()

        # Handle common response formats
        if isinstance(data, list):
            return data
        elif isinstance(data, dict):
            # Try common wrapper keys
            for key in ("data", "results", "items", "records", "rows"):
                if key in data and isinstance(data[key], list):
                    return data[key]
            return [data]
        return []


async def fetch_csv_url(source: SourceConfig) -> list[dict]:
    """Fetch and parse a CSV from a URL."""
    if not HAS_HTTPX:
        raise ImportError("httpx required: pip install httpx")

    async with httpx.AsyncClient(timeout=source.timeout) as client:
        resp = await client.get(source.url, headers=source.headers)
        resp.raise_for_status()

        reader = csv.DictReader(io.StringIO(resp.text))
        return list(reader)


async def fetch_graphql(source: SourceConfig) -> list[dict]:
    """Fetch from a GraphQL endpoint."""
    if not HAS_HTTPX:
        raise ImportError("httpx required: pip install httpx")

    async with httpx.AsyncClient(timeout=source.timeout) as client:
        payload = {"query": source.query}
        resp = await client.post(source.url, json=payload, headers=source.headers)
        resp.raise_for_status()
        data = resp.json()

        # Navigate GraphQL response
        if "data" in data:
            result = data["data"]
            if isinstance(result, dict):
                # Return first list found in data
                for v in result.values():
                    if isinstance(v, list):
                        return v
                return [result]
            return result if isinstance(result, list) else [result]
        return []


async def fetch_websocket(source: SourceConfig) -> list[dict]:
    """Fetch records from a WebSocket endpoint."""
    if not HAS_WS:
        raise ImportError("websockets required: pip install websockets")

    records = []
    async with websockets.connect(source.url) as ws:
        try:
            while True:
                msg = await asyncio.wait_for(ws.recv(), timeout=source.timeout)
                data = json.loads(msg)
                if isinstance(data, list):
                    records.extend(data)
                elif isinstance(data, dict):
                    if "done" in data and data["done"]:
                        break
                    records.append(data)
        except asyncio.TimeoutError:
            pass  # Normal end of stream
        except Exception as e:
            logger.warning(f"WebSocket error: {e}")

    return records


async def fetch_file(source: SourceConfig) -> list[dict]:
    """Read records from a local file (JSON, CSV, JSONL)."""
    p = Path(source.path or source.url)
    content = p.read_text(encoding="utf-8")

    if p.suffix == ".csv":
        reader = csv.DictReader(io.StringIO(content))
        return list(reader)
    elif p.suffix == ".jsonl":
        return [json.loads(line) for line in content.strip().splitlines() if line.strip()]
    else:
        data = json.loads(content)
        return data if isinstance(data, list) else [data]


FETCHERS = {
    "rest": fetch_rest,
    "csv": fetch_csv_url,
    "graphql": fetch_graphql,
    "websocket": fetch_websocket,
    "file": fetch_file,
}


# --- Normalization ---

def normalize_record(record: dict, source: SourceConfig) -> dict:
    """Normalize a record using the source's field mapping."""
    normalized = {"_source": source.id}

    if source.field_map:
        for src_field, norm_field in source.field_map.items():
            value = record.get(src_field)
            if value is not None:
                normalized[norm_field] = value
    else:
        # No mapping: pass through all fields
        normalized.update(record)

    # Ensure common fields exist
    if "id" not in normalized:
        # Generate a deterministic ID
        import hashlib
        raw = json.dumps(record, sort_keys=True, default=str)
        normalized["id"] = hashlib.sha256(raw.encode()).hexdigest()[:12]

    if "timestamp" not in normalized:
        # Try common timestamp field names
        for ts_field in ("created_at", "date", "time", "created", "updated_at", "modified"):
            if ts_field in record:
                normalized["timestamp"] = str(record[ts_field])
                break
        else:
            normalized["timestamp"] = datetime.now(timezone.utc).isoformat()

    return normalized


# --- Pipeline ---

@dataclass
class SourceResult:
    source_id: str
    status: str  # success, failed
    record_count: int = 0
    duration_s: float = 0.0
    error: str | None = None


async def fetch_source_with_retry(source: SourceConfig) -> tuple[list[dict], SourceResult]:
    """Fetch from a source with retry logic."""
    fetcher = FETCHERS.get(source.type)
    if not fetcher:
        return [], SourceResult(source.id, "failed", error=f"Unknown source type: {source.type}")

    last_error = None
    for attempt in range(source.retries + 1):
        start = time.monotonic()
        try:
            logger.info(f"[{source.id}] Fetching (attempt {attempt + 1})...")
            records = await fetcher(source)
            duration = time.monotonic() - start

            # Normalize records
            normalized = [normalize_record(r, source) for r in records]

            # Filter for incremental updates
            if source.since_field and source.since_value:
                normalized = [r for r in normalized
                              if str(r.get(source.since_field, "")) > source.since_value]

            logger.info(f"[{source.id}] Got {len(normalized)} records in {duration:.2f}s")
            return normalized, SourceResult(source.id, "success", len(normalized), duration)

        except Exception as e:
            last_error = str(e)
            duration = time.monotonic() - start
            logger.warning(f"[{source.id}] Attempt {attempt + 1} failed: {e}")
            if attempt < source.retries:
                delay = source.backoff_base ** attempt
                await asyncio.sleep(delay)

    return [], SourceResult(source.id, "failed", 0, duration, last_error)


async def run_pipeline(config: PipelineConfig) -> dict:
    """Run the full aggregation pipeline."""
    start = time.monotonic()
    semaphore = asyncio.Semaphore(config.max_concurrency)

    async def bounded_fetch(source):
        async with semaphore:
            return await fetch_source_with_retry(source)

    # Fetch all sources concurrently
    tasks = [bounded_fetch(s) for s in config.sources]
    results = await asyncio.gather(*tasks)

    # Merge all records
    all_records = []
    source_stats = []
    for records, stat in results:
        all_records.extend(records)
        source_stats.append(asdict(stat))

    # Deduplicate
    if config.deduplicate_by:
        seen = {}
        deduped = []
        for r in all_records:
            key = r.get(config.deduplicate_by)
            if key not in seen:
                seen[key] = True
                deduped.append(r)
        dupes_removed = len(all_records) - len(deduped)
        all_records = deduped
    else:
        dupes_removed = 0

    # Sort
    def sort_key(r):
        val = r.get(config.sort_by, "")
        return str(val) if val is not None else ""

    all_records.sort(key=sort_key)

    total_time = time.monotonic() - start

    output = {
        "total_records": len(all_records),
        "duplicates_removed": dupes_removed,
        "total_duration_s": round(total_time, 3),
        "sources": source_stats,
        "records": all_records,
    }

    # Write output
    if config.output_path:
        Path(config.output_path).write_text(json.dumps(output, indent=2, default=str))
        logger.info(f"Output written to {config.output_path}")

    return output


# --- CLI ---

async def main():
    if len(sys.argv) < 2:
        print("Usage: python data_aggregator.py <pipeline_config.json>")
        sys.exit(1)

    config = load_config(sys.argv[1])
    output = await run_pipeline(config)

    # Print summary (not full records)
    summary = {k: v for k, v in output.items() if k != "records"}
    summary["sample_records"] = output["records"][:3]
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())

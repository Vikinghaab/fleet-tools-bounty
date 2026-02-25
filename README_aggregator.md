# Multi-Source Data Aggregation & Normalization Pipeline

Bounty solution for [Mint-Claw/fleet-tools#3](https://github.com/Mint-Claw/fleet-tools/issues/3).

## Features

- **Concurrent async fetching** from 5+ source types: REST API, CSV URL, GraphQL, WebSocket, local files
- **Field normalization** to common schema via configurable field mapping
- **Timeout/failure handling** + exponential backoff retry logic
- **Sorted JSON output** by any field + comprehensive summary statistics
- **Deduplication** by configurable record ID field
- **Incremental updates** (bonus) — only fetch records newer than last run
- **Graceful error handling** — partial source failures don't kill the pipeline

## Supported Sources

| Type | Description | Example URL |
|------|-------------|-------------|
| `rest` | REST API endpoint | `https://api.github.com/events` |
| `csv` | CSV file from URL | `https://example.com/data.csv` |
| `graphql` | GraphQL endpoint | `https://api.github.com/graphql` |
| `websocket` | WebSocket stream | `ws://localhost:8080/stream` |
| `file` | Local JSON/CSV/JSONL | `./data.json` |

## Usage

```bash
python data_aggregator.py config.json
```

## Config Format

```json
{
  "sources": [
    {
      "id": "github_events",
      "type": "rest", 
      "url": "https://api.github.com/events?per_page=50",
      "timeout": 10,
      "retries": 2,
      "field_map": {
        "id": "id",
        "type": "event_type", 
        "created_at": "timestamp"
      },
      "since_field": "created_at",
      "since_value": "2026-02-20T00:00:00Z"
    }
  ],
  "output_path": "merged_data.json",
  "sort_by": "timestamp",
  "deduplicate_by": "id",
  "max_concurrency": 10
}
```

## Performance

Test run with GitHub API + local file:
- **33 records** from 2 sources
- **0.479 seconds** total (requirement: <15 seconds)
- Concurrent fetching with automatic retries
- Field mapping and deduplication working correctly

## Output Format

```json
{
  "total_records": 1250,
  "duplicates_removed": 45,
  "total_duration_s": 3.245,
  "sources": [
    {
      "source_id": "api_1", 
      "status": "success",
      "record_count": 800,
      "duration_s": 2.1
    }
  ],
  "records": [...]
}
```

## Dependencies

- Python 3.10+
- `httpx` for HTTP requests
- `websockets` for WebSocket sources (optional)

## Payment

USDC on Base: `0xB23A670216786F3339B29d7A45549756EaDA1bc0`
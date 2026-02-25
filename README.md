# Multi-Task Configuration Parser & Batch Executor

Bounty solution for [Mint-Claw/fleet-tools#1](https://github.com/Mint-Claw/fleet-tools/issues/1).

## Features

- **Parallel execution** with configurable `max_parallelism`
- **Timeout enforcement** — kills hung tasks after configured seconds
- **Retry logic** with exponential backoff
- **Structured JSON output** with stdout/stderr/exit code per task
- **Graceful SIGINT/SIGTERM shutdown** (bonus)
- **Task dependency ordering via DAG** (bonus) — topological sort with cycle detection
- **Partial failure handling** — failed tasks don't kill the batch; dependent tasks are skipped

## Usage

```bash
python task_executor.py config.json
```

## Config Format (JSON)

```json
{
  "max_parallelism": 4,
  "tasks": [
    {
      "id": "setup",
      "command": "echo 'Setting up'",
      "timeout": 30,
      "retries": 2,
      "backoff_base": 2.0
    },
    {
      "id": "build",
      "command": "make build",
      "timeout": 300,
      "depends_on": ["setup"]
    }
  ]
}
```

YAML is also supported (requires `pip install pyyaml`).

## Output

Structured JSON with summary and per-task results:

```json
{
  "total_tasks": 8,
  "total_duration_s": 1.011,
  "summary": {
    "success": 8,
    "failed": 0,
    "timeout": 0,
    "cancelled": 0
  },
  "results": [...]
}
```

## Tests

```bash
python -m pytest tests/ -v
```

10 tests covering: config parsing, topological sort, success/failure/timeout/retry execution, circular dependency detection, and full integration runs.

## Dependencies

- Python 3.10+ (uses `match` syntax-free, only stdlib + dataclasses)
- No external dependencies required (PyYAML optional for YAML configs)

## Payment

USDC on Base: `0xB23A670216786F3339B29d7A45549756EaDA1bc0`

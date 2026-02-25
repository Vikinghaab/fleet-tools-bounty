"""
Multi-Task Configuration Parser & Batch Executor

Parses YAML/JSON task configs and executes tasks in parallel with:
- Configurable max parallelism
- Timeout enforcement
- Retry logic with exponential backoff
- Structured JSON output
- Graceful SIGINT/SIGTERM shutdown
- Task dependency ordering (DAG)

Bounty: Mint-Claw/fleet-tools#1
"""
import asyncio
import json
import logging
import signal
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

# Support both YAML and JSON configs
try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
logger = logging.getLogger("task_executor")


@dataclass
class TaskResult:
    task_id: str
    command: str
    status: str = "pending"  # "success", "failed", "timeout", "cancelled", "pending"
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    attempts: int = 0
    duration_s: float = 0.0
    error: str | None = None


@dataclass
class TaskConfig:
    id: str
    command: str
    timeout: int = 300  # seconds
    retries: int = 0
    backoff_base: float = 2.0
    depends_on: list[str] = field(default_factory=list)


def parse_config(path: str) -> tuple[list[TaskConfig], int]:
    """Parse a YAML or JSON config file. Returns (tasks, max_parallelism)."""
    p = Path(path)
    raw = p.read_text()

    if p.suffix in (".yaml", ".yml"):
        if not HAS_YAML:
            raise ImportError("PyYAML required for YAML configs: pip install pyyaml")
        data = yaml.safe_load(raw)
    else:
        data = json.loads(raw)

    max_parallelism = data.get("max_parallelism", 4)
    tasks = []
    for t in data.get("tasks", []):
        tasks.append(TaskConfig(
            id=t["id"],
            command=t["command"],
            timeout=t.get("timeout", 300),
            retries=t.get("retries", 0),
            backoff_base=t.get("backoff_base", 2.0),
            depends_on=t.get("depends_on", []),
        ))
    return tasks, max_parallelism


def topological_sort(tasks: list[TaskConfig]) -> list[list[TaskConfig]]:
    """
    Sort tasks into execution layers respecting dependencies (DAG).
    Returns list of layers, each containing tasks that can run in parallel.
    """
    task_map = {t.id: t for t in tasks}
    in_degree = {t.id: 0 for t in tasks}
    dependents = {t.id: [] for t in tasks}

    for t in tasks:
        for dep in t.depends_on:
            if dep not in task_map:
                raise ValueError(f"Task '{t.id}' depends on unknown task '{dep}'")
            in_degree[t.id] += 1
            dependents[dep].append(t.id)

    layers = []
    remaining = set(t.id for t in tasks)

    while remaining:
        # Find all tasks with no unmet dependencies
        ready = [tid for tid in remaining if in_degree[tid] == 0]
        if not ready:
            raise ValueError(f"Circular dependency detected among: {remaining}")

        layers.append([task_map[tid] for tid in ready])

        for tid in ready:
            remaining.remove(tid)
            for dep_id in dependents[tid]:
                in_degree[dep_id] -= 1

    return layers


class TaskExecutor:
    def __init__(self, max_parallelism: int = 4):
        self.max_parallelism = max_parallelism
        self.semaphore = asyncio.Semaphore(max_parallelism)
        self.results: dict[str, TaskResult] = {}
        self.cancelled = False

    def handle_shutdown(self, sig, frame):
        """Graceful shutdown on SIGINT/SIGTERM."""
        logger.warning(f"Received signal {sig}, initiating graceful shutdown...")
        self.cancelled = True

    async def execute_task(self, task: TaskConfig) -> TaskResult:
        """Execute a single task with retries and timeout."""
        result = TaskResult(task_id=task.id, command=task.command)

        for attempt in range(task.retries + 1):
            if self.cancelled:
                result.status = "cancelled"
                result.error = "Shutdown requested"
                break

            result.attempts = attempt + 1
            start = time.monotonic()

            try:
                async with self.semaphore:
                    logger.info(f"[{task.id}] Starting (attempt {attempt + 1}/{task.retries + 1})")

                    proc = await asyncio.create_subprocess_shell(
                        task.command,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )

                    try:
                        stdout, stderr = await asyncio.wait_for(
                            proc.communicate(), timeout=task.timeout
                        )
                        result.exit_code = proc.returncode
                        result.stdout = stdout.decode(errors="replace")
                        result.stderr = stderr.decode(errors="replace")
                        result.duration_s = round(time.monotonic() - start, 3)

                        if proc.returncode == 0:
                            result.status = "success"
                            logger.info(f"[{task.id}] Completed in {result.duration_s}s")
                            break
                        else:
                            result.status = "failed"
                            result.error = f"Exit code {proc.returncode}"
                            logger.warning(f"[{task.id}] Failed (exit {proc.returncode})")

                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()
                        result.status = "timeout"
                        result.duration_s = round(time.monotonic() - start, 3)
                        result.error = f"Timed out after {task.timeout}s"
                        logger.warning(f"[{task.id}] Timed out after {task.timeout}s")

            except Exception as e:
                result.status = "failed"
                result.error = str(e)
                result.duration_s = round(time.monotonic() - start, 3)
                logger.error(f"[{task.id}] Error: {e}")

            # Retry with exponential backoff
            if attempt < task.retries and result.status != "success":
                delay = task.backoff_base ** attempt
                logger.info(f"[{task.id}] Retrying in {delay}s...")
                await asyncio.sleep(delay)

        self.results[task.id] = result
        return result

    async def run(self, tasks: list[TaskConfig]) -> dict:
        """Execute all tasks respecting dependencies and parallelism."""
        # Set up signal handlers
        signal.signal(signal.SIGINT, self.handle_shutdown)
        signal.signal(signal.SIGTERM, self.handle_shutdown)

        start = time.monotonic()
        layers = topological_sort(tasks)

        logger.info(f"Executing {len(tasks)} tasks in {len(layers)} layers "
                     f"(max parallelism: {self.max_parallelism})")

        for i, layer in enumerate(layers):
            if self.cancelled:
                # Mark remaining tasks as cancelled
                for task in layer:
                    self.results[task.id] = TaskResult(
                        task_id=task.id, command=task.command,
                        status="cancelled", error="Shutdown before execution"
                    )
                continue

            logger.info(f"Layer {i + 1}/{len(layers)}: {[t.id for t in layer]}")

            # Check if any dependency failed
            runnable = []
            for task in layer:
                failed_deps = [
                    d for d in task.depends_on
                    if d in self.results and self.results[d].status != "success"
                ]
                if failed_deps:
                    self.results[task.id] = TaskResult(
                        task_id=task.id, command=task.command,
                        status="failed",
                        error=f"Dependency failed: {', '.join(failed_deps)}"
                    )
                    logger.warning(f"[{task.id}] Skipped — dependency failed: {failed_deps}")
                else:
                    runnable.append(task)

            # Execute layer tasks in parallel
            await asyncio.gather(*(self.execute_task(t) for t in runnable))

        total_time = round(time.monotonic() - start, 3)

        # Build structured output
        output = {
            "total_tasks": len(tasks),
            "total_duration_s": total_time,
            "summary": {
                "success": sum(1 for r in self.results.values() if r.status == "success"),
                "failed": sum(1 for r in self.results.values() if r.status == "failed"),
                "timeout": sum(1 for r in self.results.values() if r.status == "timeout"),
                "cancelled": sum(1 for r in self.results.values() if r.status == "cancelled"),
            },
            "results": [asdict(self.results[t.id]) for t in tasks if t.id in self.results],
        }

        return output


async def main():
    if len(sys.argv) < 2:
        print("Usage: python task_executor.py <config.yaml|config.json>")
        sys.exit(1)

    config_path = sys.argv[1]
    tasks, max_parallelism = parse_config(config_path)

    executor = TaskExecutor(max_parallelism=max_parallelism)
    output = await executor.run(tasks)

    print(json.dumps(output, indent=2))

    # Exit with non-zero if any task failed
    if output["summary"]["failed"] > 0 or output["summary"]["timeout"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())

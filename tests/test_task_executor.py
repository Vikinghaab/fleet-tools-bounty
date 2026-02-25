"""Unit tests for task_executor."""
import asyncio
import json
import pytest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from task_executor import TaskConfig, TaskExecutor, topological_sort, parse_config


def test_parse_json_config():
    tasks, max_p = parse_config("tests/config_basic.json")
    assert len(tasks) == 8
    assert max_p == 4
    assert tasks[0].id == "task1"


def test_topological_sort_no_deps():
    tasks = [TaskConfig(id="a", command="echo a"), TaskConfig(id="b", command="echo b")]
    layers = topological_sort(tasks)
    assert len(layers) == 1
    assert len(layers[0]) == 2


def test_topological_sort_chain():
    tasks = [
        TaskConfig(id="a", command="echo a"),
        TaskConfig(id="b", command="echo b", depends_on=["a"]),
        TaskConfig(id="c", command="echo c", depends_on=["b"]),
    ]
    layers = topological_sort(tasks)
    assert len(layers) == 3
    assert layers[0][0].id == "a"
    assert layers[1][0].id == "b"
    assert layers[2][0].id == "c"


def test_topological_sort_circular():
    tasks = [
        TaskConfig(id="a", command="echo a", depends_on=["b"]),
        TaskConfig(id="b", command="echo b", depends_on=["a"]),
    ]
    with pytest.raises(ValueError, match="Circular"):
        topological_sort(tasks)


def test_execute_success():
    async def _run():
        executor = TaskExecutor(max_parallelism=2)
        task = TaskConfig(id="test", command="echo hello", timeout=5)
        result = await executor.execute_task(task)
        assert result.status == "success"
        assert result.exit_code == 0
        assert "hello" in result.stdout
    asyncio.run(_run())


def test_execute_failure():
    async def _run():
        executor = TaskExecutor(max_parallelism=2)
        task = TaskConfig(id="fail", command="exit 1", timeout=5)
        result = await executor.execute_task(task)
        assert result.status == "failed"
        assert result.exit_code == 1
    asyncio.run(_run())


def test_execute_timeout():
    async def _run():
        executor = TaskExecutor(max_parallelism=2)
        task = TaskConfig(id="slow", command="sleep 30", timeout=1)
        result = await executor.execute_task(task)
        assert result.status == "timeout"
    asyncio.run(_run())


def test_execute_retry():
    async def _run():
        executor = TaskExecutor(max_parallelism=2)
        task = TaskConfig(id="flaky", command="exit 1", timeout=5, retries=2, backoff_base=0.1)
        result = await executor.execute_task(task)
        assert result.attempts == 3
        assert result.status == "failed"
    asyncio.run(_run())


def test_full_run_basic():
    async def _run():
        tasks, max_p = parse_config("tests/config_basic.json")
        executor = TaskExecutor(max_parallelism=max_p)
        output = await executor.run(tasks)
        assert output["summary"]["success"] == 8
        assert output["total_duration_s"] < 300
    asyncio.run(_run())


def test_full_run_deps():
    async def _run():
        tasks, max_p = parse_config("tests/config_deps.json")
        executor = TaskExecutor(max_parallelism=max_p)
        output = await executor.run(tasks)
        assert output["summary"]["success"] == 8
    asyncio.run(_run())


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

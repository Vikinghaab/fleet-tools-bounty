"""Tests for data_aggregator."""
import asyncio
import json
import tempfile
from pathlib import Path
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from data_aggregator import (
    SourceConfig, PipelineConfig, normalize_record, 
    fetch_file, run_pipeline, load_config
)


def test_normalize_record():
    """Test record normalization with field mapping."""
    record = {"name": "test", "created": "2026-01-01", "value": 123}
    source = SourceConfig(
        id="test_source",
        type="file", 
        field_map={"name": "title", "created": "timestamp"}
    )
    
    result = normalize_record(record, source)
    assert result["title"] == "test"
    assert result["timestamp"] == "2026-01-01"
    assert "_source" in result
    assert "id" in result  # Auto-generated


def test_normalize_no_mapping():
    """Test record normalization without field mapping."""
    record = {"id": "123", "data": "test"}
    source = SourceConfig(id="test", type="file")
    
    result = normalize_record(record, source)
    assert result["id"] == "123"
    assert result["data"] == "test"
    assert "timestamp" in result  # Auto-generated


def test_fetch_file_json():
    """Test fetching from JSON file."""
    def _run():
        async def _async():
            with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
                json.dump([{"a": 1}, {"a": 2}], f)
                temp_path = f.name
            
            try:
                source = SourceConfig(id="test", type="file", path=temp_path)
                result = await fetch_file(source)
                assert len(result) == 2
                assert result[0]["a"] == 1
            finally:
                Path(temp_path).unlink()
        
        return asyncio.run(_async())
    
    _run()


def test_fetch_file_csv():
    """Test fetching from CSV file."""
    def _run():
        async def _async():
            with tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False) as f:
                f.write("name,value\ntest1,100\ntest2,200\n")
                temp_path = f.name
            
            try:
                source = SourceConfig(id="test", type="file", path=temp_path)
                result = await fetch_file(source)
                assert len(result) == 2
                assert result[0]["name"] == "test1"
                assert result[1]["value"] == "200"
            finally:
                Path(temp_path).unlink()
        
        return asyncio.run(_async())
    
    _run()


def test_load_config():
    """Test config loading."""
    config_data = {
        "sources": [
            {"id": "test", "type": "file", "path": "test.json"},
        ],
        "sort_by": "date",
        "deduplicate_by": "key"
    }
    
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        json.dump(config_data, f)
        temp_path = f.name
    
    try:
        config = load_config(temp_path)
        assert len(config.sources) == 1
        assert config.sources[0].id == "test"
        assert config.sort_by == "date"
        assert config.deduplicate_by == "key"
    finally:
        Path(temp_path).unlink()


def test_pipeline_with_file_source():
    """Test full pipeline with file source."""
    def _run():
        async def _async():
            # Create test data
            test_records = [
                {"id": "1", "name": "first", "date": "2026-01-01"},
                {"id": "2", "name": "second", "date": "2026-01-02"},
                {"id": "1", "name": "duplicate", "date": "2026-01-03"},  # Duplicate ID
            ]
            
            with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
                json.dump(test_records, f)
                data_path = f.name
            
            # Create config
            config = PipelineConfig(
                sources=[SourceConfig(id="test", type="file", path=data_path)],
                sort_by="date",
                deduplicate_by="id",
                output_path=""  # No file output
            )
            
            try:
                result = await run_pipeline(config)
                
                # Should have deduplicated (removed 1 duplicate)
                assert result["total_records"] == 2
                assert result["duplicates_removed"] == 1
                assert len(result["sources"]) == 1
                assert result["sources"][0]["status"] == "success"
                
                # Records should be sorted by date
                records = result["records"]
                assert records[0]["date"] == "2026-01-01"
                assert records[1]["date"] == "2026-01-02"
                
            finally:
                Path(data_path).unlink()
        
        return asyncio.run(_async())
    
    _run()


if __name__ == "__main__":
    test_normalize_record()
    test_normalize_no_mapping()
    test_fetch_file_json()
    test_fetch_file_csv()
    test_load_config()
    test_pipeline_with_file_source()
    print("All tests passed!")
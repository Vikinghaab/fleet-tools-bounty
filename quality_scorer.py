"""
Multi-Dimensional Quality Scoring Algorithm

Evaluates structured submissions against rubrics and returns
a normalized 0-1 quality score with feedback per dimension.

Bounty: Mint-Claw/fleet-tools#4
"""
import json
import re
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False


# --- Data Models ---

@dataclass
class DimensionScore:
    name: str
    score: float  # 0.0 - 1.0
    weight: float
    feedback: str
    details: list[str] = field(default_factory=list)


@dataclass
class QualityReport:
    overall_score: float
    grade: str  # A, B, C, D, F
    input_format: str
    dimensions: list[DimensionScore] = field(default_factory=list)
    summary: str = ""


# --- Format Detection ---

def detect_format(content: str) -> str:
    """Auto-detect input format."""
    content = content.strip()

    # JSON
    if content.startswith(("{", "[")):
        try:
            json.loads(content)
            return "json"
        except json.JSONDecodeError:
            pass

    # YAML (has key: value patterns, not markdown headers)
    if HAS_YAML and re.search(r"^\w[\w\s]*:\s", content, re.MULTILINE):
        if not content.startswith("#") or re.search(r"^[a-z][\w]*:", content, re.MULTILINE):
            try:
                result = yaml.safe_load(content)
                if isinstance(result, dict):
                    return "yaml"
            except yaml.YAMLError:
                pass

    # Markdown (headers, lists, code blocks)
    md_signals = [
        r"^#{1,6}\s",       # headers
        r"^\s*[-*+]\s",     # unordered lists
        r"^\s*\d+\.\s",     # ordered lists
        r"^```",            # code blocks
        r"\[.*\]\(.*\)",    # links
    ]
    md_count = sum(1 for p in md_signals if re.search(p, content, re.MULTILINE))
    if md_count >= 2:
        return "markdown"

    return "plaintext"


# --- Dimension Scorers ---

def score_completeness(content: str, fmt: str, rubric: dict | None = None) -> DimensionScore:
    """How complete is the submission? Checks for required fields/sections."""
    score = 0.0
    details = []
    required = rubric.get("required_fields", []) if rubric else []

    if fmt == "json":
        try:
            data = json.loads(content)
            if isinstance(data, dict):
                present = set(data.keys())
                if required:
                    found = present & set(required)
                    score = len(found) / len(required) if required else 1.0
                    missing = set(required) - found
                    if missing:
                        details.append(f"Missing fields: {', '.join(sorted(missing))}")
                    if found:
                        details.append(f"Present fields: {', '.join(sorted(found))}")
                else:
                    # No rubric: score by field count and depth
                    score = min(1.0, len(data) / 5)
                    details.append(f"{len(data)} top-level fields")

                # Check for empty values
                empty = [k for k, v in data.items() if v in (None, "", [], {})]
                if empty:
                    score *= 0.8
                    details.append(f"Empty values: {', '.join(empty)}")
        except json.JSONDecodeError:
            score = 0.1
            details.append("Invalid JSON")

    elif fmt == "yaml":
        if HAS_YAML:
            try:
                data = yaml.safe_load(content)
                if isinstance(data, dict):
                    if required:
                        found = set(data.keys()) & set(required)
                        score = len(found) / len(required)
                    else:
                        score = min(1.0, len(data) / 5)
                    details.append(f"{len(data)} top-level keys")
            except yaml.YAMLError:
                score = 0.1
                details.append("Invalid YAML")

    elif fmt == "markdown":
        headers = re.findall(r"^#{1,6}\s+(.+)", content, re.MULTILINE)
        if required:
            found = sum(1 for r in required if any(r.lower() in h.lower() for h in headers))
            score = found / len(required)
        else:
            score = min(1.0, len(headers) / 3)
        details.append(f"{len(headers)} sections found")

        # Check for content under headers
        sections_with_content = 0
        for i, h in enumerate(headers):
            # Simple check: text between this header and next
            pattern = re.escape(h) + r"\n(.+?)(?=\n#|\Z)"
            match = re.search(pattern, content, re.DOTALL)
            if match and len(match.group(1).strip()) > 20:
                sections_with_content += 1
        if headers:
            content_ratio = sections_with_content / len(headers)
            score = score * 0.5 + content_ratio * 0.5
            details.append(f"{sections_with_content}/{len(headers)} sections have content")

    else:  # plaintext
        words = len(content.split())
        lines = len(content.strip().splitlines())
        score = min(1.0, words / 100)
        details.append(f"{words} words, {lines} lines")

    feedback = _completeness_feedback(score)
    return DimensionScore("Completeness", round(score, 3), 0.25, feedback, details)


def score_compliance(content: str, fmt: str, rubric: dict | None = None) -> DimensionScore:
    """Does the submission follow the expected format and conventions?"""
    score = 1.0
    details = []
    penalties = []

    # Format-specific checks
    if fmt == "json":
        try:
            data = json.loads(content)
            details.append("Valid JSON ✓")

            # Check for consistent types
            if isinstance(data, dict):
                type_counts = {}
                for v in data.values():
                    t = type(v).__name__
                    type_counts[t] = type_counts.get(t, 0) + 1
                details.append(f"Value types: {type_counts}")
        except json.JSONDecodeError:
            score = 0.2
            penalties.append("Invalid JSON format (-0.8)")

    elif fmt == "markdown":
        # Check header hierarchy
        levels = [len(m) for m in re.findall(r"^(#+)\s", content, re.MULTILINE)]
        if levels and levels[0] != 1:
            score -= 0.1
            penalties.append("Doesn't start with H1 (-0.1)")
        for i in range(1, len(levels)):
            if levels[i] > levels[i-1] + 1:
                score -= 0.05
                penalties.append(f"Header level jump: H{levels[i-1]} → H{levels[i]} (-0.05)")
                break

        # Check for broken links
        links = re.findall(r"\[([^\]]*)\]\(([^)]*)\)", content)
        empty_links = [(t, u) for t, u in links if not u.strip()]
        if empty_links:
            score -= 0.1
            penalties.append(f"{len(empty_links)} broken links (-0.1)")

    # Universal checks
    if len(content.strip()) < 10:
        score = 0.1
        penalties.append("Content too short (-0.9)")

    # Check encoding
    try:
        content.encode("utf-8")
        details.append("UTF-8 valid ✓")
    except UnicodeEncodeError:
        score -= 0.1
        penalties.append("Encoding issues (-0.1)")

    score = max(0.0, min(1.0, score))
    feedback = "Fully compliant." if score > 0.9 else f"Issues found: {'; '.join(penalties)}"
    return DimensionScore("Compliance", round(score, 3), 0.20, feedback, details + penalties)


def score_coverage(content: str, fmt: str, rubric: dict | None = None) -> DimensionScore:
    """How thoroughly does the submission cover the topic?"""
    score = 0.0
    details = []
    topics = rubric.get("expected_topics", []) if rubric else []

    content_lower = content.lower()
    words = content_lower.split()
    unique_words = set(words)

    if topics:
        covered = [t for t in topics if t.lower() in content_lower]
        score = len(covered) / len(topics) if topics else 1.0
        missing = [t for t in topics if t.lower() not in content_lower]
        if covered:
            details.append(f"Topics covered: {', '.join(covered)}")
        if missing:
            details.append(f"Topics missing: {', '.join(missing)}")
    else:
        # Heuristic: vocabulary richness + length
        vocab_ratio = len(unique_words) / max(len(words), 1)
        length_score = min(1.0, len(words) / 200)
        score = vocab_ratio * 0.4 + length_score * 0.6
        details.append(f"Vocabulary richness: {vocab_ratio:.2f}")
        details.append(f"Length score: {length_score:.2f}")

    # Check for examples/code
    has_code = bool(re.search(r"```[\s\S]*?```|`[^`]+`", content))
    has_examples = "example" in content_lower or "e.g." in content_lower
    if has_code:
        score = min(1.0, score + 0.1)
        details.append("Contains code examples ✓")
    if has_examples:
        score = min(1.0, score + 0.05)
        details.append("Contains examples ✓")

    score = max(0.0, min(1.0, score))
    feedback = _coverage_feedback(score, details)
    return DimensionScore("Coverage", round(score, 3), 0.20, feedback, details)


def score_clarity(content: str, fmt: str, rubric: dict | None = None) -> DimensionScore:
    """How clear and readable is the submission?"""
    score = 1.0
    details = []

    sentences = re.split(r'[.!?]+', content)
    sentences = [s.strip() for s in sentences if len(s.strip()) > 5]

    if sentences:
        # Average sentence length (words)
        avg_len = sum(len(s.split()) for s in sentences) / len(sentences)
        if avg_len > 35:
            score -= 0.2
            details.append(f"Long sentences (avg {avg_len:.0f} words) — hard to read (-0.2)")
        elif avg_len < 5:
            score -= 0.1
            details.append(f"Very short sentences (avg {avg_len:.0f} words) (-0.1)")
        else:
            details.append(f"Good sentence length (avg {avg_len:.0f} words) ✓")

    # Check for structure (headers, lists, paragraphs)
    has_structure = bool(re.search(r"^#{1,6}\s|^\s*[-*]\s|^\s*\d+\.", content, re.MULTILINE))
    if has_structure:
        details.append("Well-structured (headers/lists) ✓")
    elif len(content) > 500:
        score -= 0.15
        details.append("Long text without structure (-0.15)")

    # Check for typo-like patterns (repeated words)
    repeated = re.findall(r"\b(\w+)\s+\1\b", content, re.IGNORECASE)
    if repeated:
        score -= 0.05 * min(len(repeated), 4)
        details.append(f"Repeated words: {', '.join(set(repeated)[:3])}")

    # Whitespace issues
    if re.search(r"  {3,}", content):
        score -= 0.05
        details.append("Excessive whitespace (-0.05)")

    score = max(0.0, min(1.0, score))
    feedback = "Clear and well-written." if score > 0.85 else f"Readability could improve. {'; '.join(d for d in details if '-' in d)}"
    return DimensionScore("Clarity", round(score, 3), 0.15, feedback, details)


def score_validity(content: str, fmt: str, rubric: dict | None = None) -> DimensionScore:
    """Is the content valid and internally consistent?"""
    score = 1.0
    details = []

    if fmt == "json":
        try:
            data = json.loads(content)
            details.append("Valid JSON ✓")

            # Check for null/undefined values
            if isinstance(data, dict):
                nulls = [k for k, v in data.items() if v is None]
                if nulls:
                    score -= 0.05 * len(nulls)
                    details.append(f"Null values: {', '.join(nulls)}")

                # Check for inconsistent array types
                for k, v in data.items():
                    if isinstance(v, list) and len(v) > 1:
                        types = set(type(i).__name__ for i in v)
                        if len(types) > 1:
                            score -= 0.1
                            details.append(f"Mixed types in '{k}': {types}")
        except json.JSONDecodeError as e:
            score = 0.1
            details.append(f"Invalid JSON: {e}")

    elif fmt == "yaml":
        if HAS_YAML:
            try:
                yaml.safe_load(content)
                details.append("Valid YAML ✓")
            except yaml.YAMLError as e:
                score = 0.1
                details.append(f"Invalid YAML: {e}")

    elif fmt == "markdown":
        # Check for unclosed code blocks
        code_blocks = content.count("```")
        if code_blocks % 2 != 0:
            score -= 0.2
            details.append("Unclosed code block (-0.2)")

        # Check for broken references
        refs = re.findall(r"\[([^\]]+)\]\[([^\]]*)\]", content)
        defs = re.findall(r"^\[([^\]]+)\]:", content, re.MULTILINE)
        for _, ref in refs:
            if ref and ref not in defs:
                score -= 0.05
                details.append(f"Undefined reference: [{ref}]")

    # Universal: check for placeholder text
    placeholders = re.findall(r"TODO|FIXME|XXX|PLACEHOLDER|lorem ipsum", content, re.IGNORECASE)
    if placeholders:
        score -= 0.1 * min(len(placeholders), 3)
        details.append(f"Placeholders found: {', '.join(set(placeholders))}")

    score = max(0.0, min(1.0, score))
    feedback = "Valid and consistent." if score > 0.9 else f"Validation issues: {'; '.join(d for d in details if '-' in d or 'Invalid' in d)}"
    return DimensionScore("Validity", round(score, 3), 0.20, feedback, details)


# --- Feedback Generators ---

def _completeness_feedback(score: float) -> str:
    if score >= 0.9:
        return "Excellent — all required elements present."
    elif score >= 0.7:
        return "Good coverage but some elements are missing. Review the requirements."
    elif score >= 0.4:
        return "Partial submission. Several required elements are absent."
    else:
        return "Incomplete. Most required elements are missing."


def _coverage_feedback(score: float, details: list) -> str:
    if score >= 0.9:
        return "Comprehensive coverage of all topics."
    elif score >= 0.7:
        return "Good coverage. Consider expanding on underrepresented topics."
    elif score >= 0.4:
        return "Moderate coverage. Key topics need more depth."
    else:
        return "Insufficient coverage. Major topics are missing or barely mentioned."


def _grade(score: float) -> str:
    if score >= 0.9:
        return "A"
    elif score >= 0.8:
        return "B"
    elif score >= 0.7:
        return "C"
    elif score >= 0.6:
        return "D"
    return "F"


# --- Main Scorer ---

def score_submission(content: str, rubric: dict | None = None) -> QualityReport:
    """Score a submission across all dimensions."""
    fmt = detect_format(content)

    dimensions = [
        score_completeness(content, fmt, rubric),
        score_compliance(content, fmt, rubric),
        score_coverage(content, fmt, rubric),
        score_clarity(content, fmt, rubric),
        score_validity(content, fmt, rubric),
    ]

    # Weighted aggregate
    total_weight = sum(d.weight for d in dimensions)
    overall = sum(d.score * d.weight for d in dimensions) / total_weight

    report = QualityReport(
        overall_score=round(overall, 3),
        grade=_grade(overall),
        input_format=fmt,
        dimensions=dimensions,
    )

    # Generate summary
    weak = [d for d in dimensions if d.score < 0.7]
    strong = [d for d in dimensions if d.score >= 0.9]

    parts = [f"Overall quality: {report.grade} ({report.overall_score:.1%})"]
    if strong:
        parts.append(f"Strengths: {', '.join(d.name for d in strong)}")
    if weak:
        parts.append(f"Needs improvement: {', '.join(d.name for d in weak)}")
    report.summary = ". ".join(parts) + "."

    return report


def score_batch(submissions: list[dict], rubric: dict | None = None) -> list[dict]:
    """Score a batch of submissions. Each item should have 'id' and 'content'."""
    results = []
    for sub in submissions:
        content = sub.get("content", "")
        report = score_submission(content, rubric)
        results.append({
            "id": sub.get("id", "unknown"),
            "overall_score": report.overall_score,
            "grade": report.grade,
            "format": report.input_format,
            "summary": report.summary,
            "dimensions": {d.name: {"score": d.score, "feedback": d.feedback} for d in report.dimensions},
        })
    return results


# --- CLI ---

def main():
    if len(sys.argv) < 2:
        print("Usage: python quality_scorer.py <submission_file> [rubric.json]")
        print("       python quality_scorer.py --batch <batch.json> [rubric.json]")
        sys.exit(1)

    rubric = None
    if "--batch" in sys.argv:
        idx = sys.argv.index("--batch")
        batch_path = sys.argv[idx + 1]
        if len(sys.argv) > idx + 2:
            rubric = json.loads(Path(sys.argv[idx + 2]).read_text())

        with open(batch_path) as f:
            submissions = json.load(f)

        start = time.monotonic()
        results = score_batch(submissions, rubric)
        elapsed = time.monotonic() - start

        output = {
            "total": len(results),
            "processing_time_s": round(elapsed, 3),
            "average_score": round(sum(r["overall_score"] for r in results) / len(results), 3),
            "results": results,
        }
        print(json.dumps(output, indent=2))
    else:
        content = Path(sys.argv[1]).read_text()
        if len(sys.argv) > 2:
            rubric = json.loads(Path(sys.argv[2]).read_text())

        report = score_submission(content, rubric)
        print(json.dumps(asdict(report), indent=2))


if __name__ == "__main__":
    main()

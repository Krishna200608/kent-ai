"""Anti-overfitting leakage guard for sealed held-out evaluation cases (H1-H4)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
from typing import Any, Iterable, List, Set, Tuple

import yaml

_REPO_ROOT = Path(__file__).resolve().parent.parent
_HELDOUT_PATH = _REPO_ROOT / "tests" / "fixtures" / "extraction_heldout.json"
_YAML_TARGETS = (
    _REPO_ROOT / "configs" / "extraction_vocabulary.yaml",
    _REPO_ROOT / "configs" / "rubric_phrase_map.yaml",
)
_PY_TARGETS = (
    _REPO_ROOT / "src" / "models" / "modality_rules.py",
    _REPO_ROOT / "src" / "models" / "span_rules.py",
    _REPO_ROOT / "src" / "models" / "postprocess.py",
)

_WORD_RE = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)?")


def _word_tokens(text: str) -> List[str]:
    return _WORD_RE.findall(text.lower())


def _heldout_3grams() -> Set[str]:
    data = json.loads(_HELDOUT_PATH.read_text(encoding="utf-8"))
    grams: Set[str] = set()

    def _add_trigrams(raw: str) -> None:
        toks = _word_tokens(raw)
        for i in range(len(toks) - 2):
            grams.add(f"{toks[i]} {toks[i + 1]} {toks[i + 2]}")

    for case in data.get("cases", []):
        _add_trigrams(str(case.get("narrative", "")))
        for bucket in ("expected", "optional", "forbidden"):
            for phrases in (case.get(bucket) or {}).values():
                for phrase in phrases or []:
                    _add_trigrams(str(phrase))
        for alias_map in (case.get("aliases") or {}).values():
            for canon, alts in (alias_map or {}).items():
                _add_trigrams(str(canon))
                for alt in alts or []:
                    _add_trigrams(str(alt))
    return grams


def _iter_yaml_strings(node: Any) -> Iterable[str]:
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(k, str):
                yield k
            yield from _iter_yaml_strings(v)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_yaml_strings(item)
    elif isinstance(node, str):
        yield node


def _literal_string_trigrams(literal: str) -> List[str]:
    """Extract contiguous multi-word sequences from config/pattern strings (splitting regex alternations)."""
    # Replace regex escapes like \s+ with space and split on regex alternation/group delimiters
    cleaned = re.sub(r"\\[sSwWdDbB][*+?]?|\\.", " ", literal)
    out: List[str] = []
    for segment in re.split(r"[|()\[\]{}^$*+?.,;:]+", cleaned):
        toks = _word_tokens(segment)
        for i in range(len(toks) - 2):
            out.append(f"{toks[i]} {toks[i + 1]} {toks[i + 2]}")
    return out


def _iter_python_non_docstring_strings(path: Path) -> Iterable[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    doc_ids: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                doc_ids.add(id(node.body[0].value))

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in doc_ids
        ):
            yield node.value


def test_no_heldout_3gram_leakage_in_configs_and_rule_modules():
    """Fail if any contiguous 3+ word held-out phrase appears in vocab YAML or rule regex/patterns."""
    heldout_grams = _heldout_3grams()
    assert len(heldout_grams) > 50

    leaks: List[Tuple[str, str, str]] = []

    for y_path in _YAML_TARGETS:
        if not y_path.exists():
            continue
        doc = yaml.safe_load(y_path.read_text(encoding="utf-8")) or {}
        for s in _iter_yaml_strings(doc):
            for gram in _literal_string_trigrams(s):
                if gram in heldout_grams:
                    leaks.append((y_path.name, gram, s))

    for p_path in _PY_TARGETS:
        if not p_path.exists():
            continue
        for s in _iter_python_non_docstring_strings(p_path):
            for gram in _literal_string_trigrams(s):
                if gram in heldout_grams:
                    leaks.append((p_path.name, gram, s))

    assert not leaks, f"Held-out 3-gram leakage detected: {leaks}"

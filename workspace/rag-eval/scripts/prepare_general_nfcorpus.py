#!/usr/bin/env python3
"""Prepare the full NFCorpus General IR test set from a local BEIR zip."""
from __future__ import annotations

import argparse
import json
import re
import zipfile
from collections import Counter
from pathlib import Path

from prepare_general_scifact import json_lines_from_zip, sha256_bytes, sha256_file


CACHE = Path(__file__).resolve().parents[1] / "cache"
DATASET_VERSION = "general-nfcorpus-full-v1"
DEFAULT_ARCHIVE = CACHE / "downloads" / "nfcorpus.zip"
DEFAULT_OUTPUT_ROOT = CACHE / DATASET_VERSION
ARCHIVE_URL = "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/nfcorpus.zip"
EXPECTED_DOCUMENTS = 3633
EXPECTED_QUERIES = 323
EXPECTED_POSITIVE_QRELS = 12334


def read_rows(archive: zipfile.ZipFile, filename: str, prefix: str) -> dict[str, dict]:
    rows = {}
    for row in json_lines_from_zip(archive, filename):
        key = row.get("_id")
        # Corpus IDs also become filenames on Windows.
        if not isinstance(key, str) or not re.fullmatch(prefix + r"-[0-9]+", key):
            raise ValueError(f"invalid NFCorpus ID in {filename}: {key!r}")
        if key in rows:
            raise ValueError(f"duplicate ID in {filename}: {key}")
        if not isinstance(row.get("text"), str) or not row["text"].strip():
            raise ValueError(f"missing text in {filename}: {key}")
        rows[key] = row
    return rows


def positive_qrels(data: bytes) -> dict[str, dict[str, int]]:
    lines = data.decode("utf-8").splitlines()
    if not lines or lines[0] != "query-id\tcorpus-id\tscore":
        raise ValueError("unexpected qrels/test.tsv header")
    qrels = {}
    for line in lines[1:]:
        query_id, document_id, score = line.split("\t")
        grade = int(score)
        if grade <= 0:
            continue
        judged = qrels.setdefault(query_id, {})
        if document_id in judged:
            raise ValueError(f"duplicate positive qrel: {query_id}, {document_id}")
        judged[document_id] = grade
    return qrels


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as output:
        for row in rows:
            output.write(json.dumps(row, ensure_ascii=False) + "\n")


def materialize(archive_path: Path, output_root: Path) -> dict:
    with zipfile.ZipFile(archive_path) as archive:
        corpus = read_rows(archive, "corpus.jsonl", "MED")
        queries = read_rows(archive, "queries.jsonl", "PLAIN")
        qrels_data = archive.read("nfcorpus/qrels/test.tsv")
        qrels = positive_qrels(qrels_data)

    relevant_ids = {doc_id for judgments in qrels.values() for doc_id in judgments}
    missing_queries = sorted(qrels.keys() - queries.keys())
    missing_docs = sorted(relevant_ids - corpus.keys())
    if missing_queries or missing_docs:
        raise ValueError(f"missing qrels targets: queries={missing_queries[:5]}, documents={missing_docs[:5]}")
    grades = Counter(grade for judgments in qrels.values() for grade in judgments.values())
    counts = (len(corpus), len(qrels), sum(grades.values()))
    expected = (EXPECTED_DOCUMENTS, EXPECTED_QUERIES, EXPECTED_POSITIVE_QRELS)
    if counts != expected:
        raise ValueError(f"expected {expected} documents, test queries and positive qrels, got {counts}")

    raw_dir = output_root / "corpus" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    copies = Counter()
    for doc_id, row in sorted(corpus.items()):
        title = (row.get("title") or "").strip()
        text = row["text"].strip()
        body = f"{title}\n\n{text}" if title else text
        # run_retrieval_v2 derives upload idempotency keys from rawSha256.
        # Preserve distinct IDs for identical articles using trailing blank
        # lines, which the Workspace text parser discards.
        copies[body] += 1
        raw = (body + "\n" * copies[body]).encode("utf-8")
        path = raw_dir / f"nfcorpus-{doc_id}.txt"
        path.write_bytes(raw)
        manifest.append({
            "documentKey": f"nfcorpus:{doc_id}",
            "sourceDocumentId": doc_id,
            "rawFile": path.relative_to(output_root).as_posix(),
            "rawSha256": sha256_bytes(raw),
            "title": title or f"NFCorpus {doc_id}",
            "suite": "general",
        })

    questions = []
    for query_id, judgments in sorted(qrels.items()):
        questions.append({
            "id": f"nfcorpus:{query_id}",
            "sourceQueryId": query_id,
            "suite": "general",
            "category": "general_nfcorpus",
            "question": queries[query_id]["text"],
            "evidences": [
                {"documentKey": f"nfcorpus:{doc_id}", "relevanceGrade": grade}
                for doc_id, grade in sorted(judgments.items())
            ],
        })

    manifest_path = output_root / "manifest" / "documents.jsonl"
    qa_path = output_root / "qa" / "test.jsonl"
    write_jsonl(manifest_path, manifest)
    write_jsonl(qa_path, questions)
    archive_sha = sha256_file(archive_path)
    qrels_sha = sha256_bytes(qrels_data)
    metadata = {
        "datasetVersion": DATASET_VERSION,
        "suite": "general",
        "kind": "public_ir_full_test",
        "notComparableToBeirLeaderboard": True,
        "source": {
            "name": "NFCorpus in BEIR JSONL/qrels format",
            "archiveUrl": ARCHIVE_URL,
            "archiveFile": str(archive_path),
            "archiveSha256": archive_sha,
            "split": "test",
            "qrelsSha256": qrels_sha,
            "upstreamLicenseNotice": "No license file in the BEIR archive. See licenses/SOURCES.md.",
        },
        "coverage": {
            "mode": "full_test",
            "corpusDocumentCount": len(manifest),
            "duplicateTextCopies": len(manifest) - len(copies),
            "queryCount": len(questions),
            "relevantDocumentCount": len(relevant_ids),
            "positiveQrelCount": sum(grades.values()),
            "relevanceGradeCounts": {str(k): grades[k] for k in sorted(grades)},
        },
        "manifestSha256": sha256_file(manifest_path),
        "qaSha256": sha256_file(qa_path),
    }
    sources = f"""# General NFCorpus source record

BEIR NFCorpus archive: {ARCHIVE_URL}
Archive SHA-256: `{archive_sha}`
Test qrels SHA-256: `{qrels_sha}`

All {len(manifest)} corpus documents and {len(questions)} test queries are included.
Only positive test qrels are used, with the original grades. Identical texts
receive extra trailing blank lines in document ID order for distinct upload keys.
Workspace parses the title and abstract without these blank lines.

The BEIR archive contains no license file. Check upstream terms before
redistributing any corpus text or annotations.
"""
    license_path = output_root / "licenses" / "SOURCES.md"
    license_path.parent.mkdir(parents=True, exist_ok=True)
    license_path.write_text(sources, encoding="utf-8", newline="\n")
    (output_root / "dataset.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE, help="local BEIR nfcorpus.zip")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    args = parser.parse_args()
    print(json.dumps(materialize(args.archive, args.output_root), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

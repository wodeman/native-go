"""Offline NFCorpus adapter tests using a small BEIR archive."""
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import prepare_general_nfcorpus as adapter
from run_retrieval_v2 import json_lines


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class NFCorpusTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.archive = Path(temp.name) / "nfcorpus.zip"
        self.output = Path(temp.name) / "dataset"
        self.corpus = [
            {"_id": "MED-3", "title": "β-carotene", "text": "营养研究"},
            {"_id": "MED-2", "title": "", "text": "Distractor"},
            {"_id": "MED-1", "title": "β-carotene", "text": "营养研究"},
        ]
        self.queries = [
            {"_id": "PLAIN-1", "text": "β-胡萝卜素"},
            {"_id": "PLAIN-2", "text": "Second question"},
            {"_id": "PLAIN-3", "text": "Train or dev only"},
            {"_id": "PLAIN-4", "text": "No positive judgment"},
        ]
        self.header = "query-id\tcorpus-id\tscore\n"
        self.qrels = [
            "PLAIN-2\tMED-3\t1", "PLAIN-1\tMED-3\t2", "PLAIN-1\tMED-1\t1",
            "PLAIN-2\tMED-2\t0", "PLAIN-4\tMED-1\t-1",
        ]

    def write_archive(self):
        with zipfile.ZipFile(self.archive, "w") as archive:
            for name, rows in (("corpus", self.corpus), ("queries", self.queries)):
                archive.writestr(f"nfcorpus/{name}.jsonl", "".join(
                    json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
            archive.writestr("nfcorpus/qrels/test.tsv", self.header + "\n".join(self.qrels) + "\n")
            for split in ("train", "dev"):
                archive.writestr(f"nfcorpus/qrels/{split}.tsv", self.header + "PLAIN-3\tMED-2\t2\n")

    def prepare(self):
        self.write_archive()
        with patch.multiple(adapter, EXPECTED_DOCUMENTS=3, EXPECTED_QUERIES=2, EXPECTED_POSITIVE_QRELS=3):
            return adapter.materialize(self.archive, self.output)

    def test_runner_reads_full_corpus_and_only_positive_test_grades(self):
        meta = self.prepare()
        manifest = json_lines(self.output / "manifest/documents.jsonl")
        questions = json_lines(self.output / "qa/test.jsonl")
        self.assertEqual(["nfcorpus:MED-1", "nfcorpus:MED-2", "nfcorpus:MED-3"],
                         [row["documentKey"] for row in manifest])
        self.assertEqual("NFCorpus MED-2", manifest[1]["title"])
        self.assertEqual(["nfcorpus:PLAIN-1", "nfcorpus:PLAIN-2"], [q["id"] for q in questions])
        self.assertEqual("β-胡萝卜素", questions[0]["question"])
        self.assertEqual("general_nfcorpus", questions[0]["category"])
        self.assertTrue(all(row["suite"] == "general" for row in manifest + questions))
        self.assertEqual([
            {"documentKey": "nfcorpus:MED-1", "relevanceGrade": 1},
            {"documentKey": "nfcorpus:MED-3", "relevanceGrade": 2},
        ], questions[0]["evidences"])
        self.assertEqual([{"documentKey": "nfcorpus:MED-3", "relevanceGrade": 1}], questions[1]["evidences"])
        self.assertEqual(2, meta["coverage"]["relevantDocumentCount"])
        self.assertEqual({"1": 2, "2": 1}, meta["coverage"]["relevanceGradeCounts"])

    def test_unique_upload_keys_keep_duplicate_articles_and_stable_order(self):
        meta = self.prepare()
        docs = json_lines(self.output / "manifest/documents.jsonl")
        self.assertEqual(1, meta["coverage"]["duplicateTextCopies"])
        self.assertEqual(3, len({doc["rawSha256"] for doc in docs}))
        for doc in docs:
            path = self.output / doc["rawFile"]
            self.assertEqual(digest(path), doc["rawSha256"])
            if doc["sourceDocumentId"] in {"MED-1", "MED-3"}:
                self.assertEqual("β-carotene\n\n营养研究", path.read_bytes().decode("utf-8").rstrip("\n"))
        self.corpus.reverse()
        self.queries.reverse()
        self.qrels.reverse()
        reordered = self.prepare()
        for key in ("manifestSha256", "qaSha256"):
            self.assertEqual(meta[key], reordered[key])

    def test_records_source_and_checksums(self):
        meta = self.prepare()
        self.assertEqual(meta, json.loads((self.output / "dataset.json").read_text(encoding="utf-8")))
        self.assertEqual("test", meta["source"]["split"])
        self.assertEqual(digest(self.archive), meta["source"]["archiveSha256"])
        with zipfile.ZipFile(self.archive) as archive:
            qrels = archive.read("nfcorpus/qrels/test.tsv")
        self.assertEqual(hashlib.sha256(qrels).hexdigest(), meta["source"]["qrelsSha256"])
        self.assertEqual(digest(self.output / "manifest/documents.jsonl"), meta["manifestSha256"])
        self.assertEqual(digest(self.output / "qa/test.jsonl"), meta["qaSha256"])
        sources = (self.output / "licenses/SOURCES.md").read_text(encoding="utf-8")
        self.assertIn(meta["source"]["archiveUrl"], sources)
        self.assertIn(digest(self.archive), sources)

    def test_incomplete_archive_fails_before_writing(self):
        self.write_archive()
        with self.assertRaisesRegex(ValueError, "3633, 323, 12334"):
            adapter.materialize(self.archive, self.output)
        self.qrels.pop(2)
        with self.assertRaisesRegex(ValueError, "positive qrels"):
            self.prepare()
        self.assertFalse(self.output.exists())

    def test_rejects_dangling_positive_references(self):
        for target in ("PLAIN-99\tMED-1\t1", "PLAIN-1\tMED-99\t2"):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "missing qrels targets"):
                self.qrels[0] = target
                self.prepare()
        self.assertFalse(self.output.exists())

    def test_rejects_duplicate_or_unsafe_ids(self):
        for key in ("MED-1", "../MED-4"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "ID in corpus.jsonl"):
                self.corpus[0]["_id"] = key
                self.prepare()
        self.assertFalse(self.output.exists())

    def test_rejects_duplicate_judgments_and_wrong_header(self):
        self.qrels.append("PLAIN-1\tMED-3\t1")
        with self.assertRaisesRegex(ValueError, "duplicate positive qrel"):
            self.prepare()
        self.header = "id\tdoc\tgrade\n"
        with self.assertRaisesRegex(ValueError, "header"):
            self.prepare()
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()

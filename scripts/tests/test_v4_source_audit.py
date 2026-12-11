import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audit_v4_sources import audit


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


class RetrievalAuditTest(unittest.TestCase):
    def test_keeps_failure_and_separates_missing_document_from_disputed_points(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            keys, tables = [], []
            write_rows(
                root / "gold.jsonl",
                [
                    {
                        "case_id": "X",
                        "points": [
                            {"id": "P", "sources": ["D"]},
                            {"id": "Q", "sources": ["E"]},
                        ],
                    }
                ],
            )
            for n, (group, sa, ma) in enumerate(
                [
                    ("legacy", "single", "legacy_multi"),
                    ("team", "strong_single", "new_multi"),
                ]
            ):
                records = []
                for i, (label, arm) in enumerate([("single", sa), ("multi", ma)]):
                    bid = f"{n}{i}"
                    status = "failed" if i and n else "ok"
                    records.append(
                        {
                            "case_id": "X",
                            "arm": label,
                            "status": status,
                            "search_history": [{"hits": ["D"]}],
                        }
                    )
                    keys.append(
                        {"case_id": "X", "arm": arm, "blind_id": bid, "status": status}
                    )
                write_rows(root / group / "raw.jsonl", records)
            write_rows(root / "pack/private/blind-key.jsonl", keys)
            for index in range(2):
                table = root / f"r{index}.csv"
                tables.append(table)
                with table.open("w") as file:
                    w = csv.writer(file)
                    w.writerow(["blind_id", "reviewed", "covered_ids"])
                    for row in keys:
                        if row["status"] == "ok":
                            w.writerow(
                                [
                                    row["blind_id"],
                                    "1",
                                    "P"
                                    if index and row["arm"] == "strong_single"
                                    else "",
                                ]
                            )
            summaries = audit(root, root, tables)
            self.assertEqual(summaries["new_multi"]["lost_to_failed_trials"], 2)
            self.assertEqual(summaries["strong_single"]["disputed_after_delivery"], 1)
            self.assertEqual(
                summaries["legacy_multi"]["missed_by_both_with_all_documents"], 1
            )
            self.assertEqual(
                summaries["legacy_multi"]["missed_by_both_without_all_documents"], 1
            )

import unittest

from fastapi.testclient import TestClient

from course_demo import app


class ReviewDemoTests(unittest.TestCase):
    def test_indexes_prompts_without_exposing_gold(self):
        with TestClient(app) as client:
            cases = client.get("/demo/cases").json()
            self.assertEqual(len(cases), 24)
            self.assertEqual(len([c for c in cases if c["id"].startswith("H")]), 12)
            self.assertTrue(all(set(c) == {"id", "category", "question"} for c in cases))

    def test_rejects_unmatched_prompts_without_search(self):
        with TestClient(app) as client:
            self.assertEqual(
                client.post(
                    "/research", json={"query": "unrelated question"}
                ).status_code,
                422,
            )
            self.assertEqual(
                client.post("/research", content=b"not json").status_code, 422
            )

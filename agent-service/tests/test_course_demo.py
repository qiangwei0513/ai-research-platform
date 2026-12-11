import unittest

from fastapi.testclient import TestClient

from course_demo import app


class ReviewDemoTests(unittest.TestCase):
    def test_indexes_prompts_without_exposing_gold(self):
        with TestClient(app) as client:
            cases = client.get("/demo/cases").json()
            self.assertEqual(len(cases), 12)
            self.assertEqual(set(cases[0]), {"id", "category", "question"})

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

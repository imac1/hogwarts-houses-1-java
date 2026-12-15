import csv
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl

import import_backlog as importer


class SourceValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (importer.ROOT / "Hogwarts_Houses_Jira_Import.csv").open(encoding="utf-8-sig", newline="") as f:
            cls.rows = list(csv.reader(f))
        cls.workbook = openpyxl.load_workbook(importer.ROOT / "Hogwarts_Houses_Product_Backlog.xlsx", data_only=True)

    def test_sources_reconcile(self):
        rows, _, _, dependencies = importer.checked_rows(self.rows, self.workbook)
        self.assertEqual(len(rows), 64)
        self.assertEqual(len(dependencies), 41)

    def test_duplicate_backlog_id_is_rejected(self):
        rows = [r[:] for r in self.rows]
        rows[2][4] = rows[1][4]
        with self.assertRaises(ValueError):
            importer.checked_rows(rows, self.workbook)

    def test_changed_priority_is_rejected(self):
        rows = [r[:] for r in self.rows]
        rows[1][5] = "Highest"
        with self.assertRaises(ValueError):
            importer.checked_rows(rows, self.workbook)

    @mock.patch("import_backlog.time.sleep")
    @mock.patch("import_backlog.subprocess.run")
    def test_transient_read_retry(self, run, sleep):
        run.side_effect = [subprocess.CompletedProcess([], 1, "", "HTTP 503"), subprocess.CompletedProcess([], 0, "{}", "")]
        self.assertEqual(importer.gh("api", "example"), {})
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once()


class WritePathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "checkpoint.json"
        self.items = {
            "E01": {"title": "Epic", "body": "Backlog ID: E01", "type": "Epic", "scope": "Original", "priority": "P2 - Medium", "points": None, "sprint": None, "parent": None},
            "S01": {"title": "Story", "body": "Backlog ID: S01", "type": "Story", "scope": "Original", "priority": "P1 - High", "points": 3.0, "sprint": "Sprint 1", "parent": "E01"},
        }
        self.deps = {("E01", "S01")}
        self.state = {"issues": {}, "labels": {"Epic": "l1", "Story": "l2", "Original": "l3"}}
        self.remote = {}
        self.created = 0
        self.fields = {
            "Status": {"id": "f1", "options": [{"name": "Backlog", "id": "s1"}]},
            "Priority": {"id": "f2", "options": [{"name": "P2 - Medium", "id": "p2"}, {"name": "P1 - High", "id": "p1"}, {"name": "P0 - Critical", "id": "p0"}]},
            "Story Points": {"id": "f3"},
            "Sprint": {"id": "f4", "configuration": {"iterations": [{"title": f"Sprint {i}", "id": f"it{i}"} for i in range(1, 9)], "completedIterations": []}},
        }
        self.patchers = [
            mock.patch.object(importer, "inventory", side_effect=self.inventory),
            mock.patch.object(importer, "setup_configuration", return_value=({"id": "repo"}, self.fields)),
            mock.patch.object(importer, "create_issue", side_effect=self.create),
            mock.patch.object(importer, "issue_details", side_effect=self.detail),
            mock.patch.object(importer, "add_issue_to_project", side_effect=self.add_project),
            mock.patch.object(importer, "update_project_field", side_effect=self.set_field),
            mock.patch.object(importer, "link_sub_issue", side_effect=self.parent),
            mock.patch.object(importer, "link_dependency", side_effect=self.dependency),
        ]
        self.mocks = [p.start() for p in self.patchers]
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(mock.patch.stopall)

    def inventory(self):
        return {bid: {"id": d["id"], "title": d["title"], "body": d["body"], "url": d["url"]} for bid, d in self.remote.items()}

    def create(self, repo, item, labels):
        self.created += 1
        bid = next(k for k, v in self.items.items() if v is item)
        d = {"id": bid, "title": item["title"], "body": item["body"], "url": "https://example/" + bid,
             "parent": None, "labels": {"nodes": [{"name": item["type"]}, {"name": item["scope"]}], "pageInfo": {"hasNextPage": False}},
             "blockedBy": {"nodes": [], "pageInfo": {"hasNextPage": False}},
             "projectItems": {"nodes": [], "pageInfo": {"hasNextPage": False}}}
        self.remote[bid] = d
        return d

    def detail(self, issue_id):
        return self.remote[issue_id]

    def add_project(self, issue_id):
        self.remote[issue_id]["projectItems"]["nodes"].append({"id": issue_id, "project": {"id": importer.PROJECT_ID}, "status": None, "priority": None, "points": None, "sprint": None})
        return issue_id

    def set_field(self, item_id, field_id, value):
        p = self.remote[item_id]["projectItems"]["nodes"][0]
        if field_id == "f1": p["status"] = {"optionId": "s1", "name": "Backlog"}
        if field_id == "f2":
            option = value["singleSelectOptionId"]
            p["priority"] = {"optionId": option, "name": {"p0": "P0 - Critical", "p1": "P1 - High", "p2": "P2 - Medium"}[option]}
        if field_id == "f3": p["points"] = {"number": value["number"]}
        if field_id == "f4":
            iteration = value["iterationId"]
            p["sprint"] = {"iterationId": iteration, "title": "Sprint " + iteration[2:]}

    def parent(self, parent_id, child_id):
        self.remote[child_id]["parent"] = {"id": parent_id}

    def dependency(self, blocked_id, blocker_id):
        self.remote[blocked_id]["blockedBy"]["nodes"].append({"id": blocker_id})

    def test_create_resume_and_verify_without_duplicate_writes(self):
        self.assertEqual(importer.resume_import(self.items, self.deps, self.state, self.path), [])
        self.assertEqual(self.created, 2)
        first_operations = len(self.state["operations"])
        restored = json.loads(self.path.read_text())
        self.assertEqual(importer.resume_import(self.items, self.deps, restored, self.path), [])
        self.assertEqual(self.created, 2)
        self.assertEqual(len(restored["operations"]), first_operations)

    def test_existing_unmanaged_issue_is_skipped(self):
        self.create("repo", self.items["E01"], [])
        with self.assertRaisesRegex(ValueError, "unmanaged"):
            importer.resume_import(self.items, self.deps, self.state, self.path)
        self.assertEqual(self.state["skipped"]["E01"], "https://example/E01")
        self.assertEqual(self.created, 1)

    def test_lost_creation_response_is_recovered(self):
        original = self.create
        def lost(repo, item, labels):
            original(repo, item, labels)
            raise RuntimeError("connection lost after write")
        self.mocks[2].side_effect = lost
        with self.assertRaisesRegex(RuntimeError, "connection lost"):
            importer.resume_import(self.items, self.deps, self.state, self.path)
        restored = json.loads(self.path.read_text())
        self.mocks[2].side_effect = original
        self.assertEqual(importer.resume_import(self.items, self.deps, restored, self.path), [])
        self.assertEqual(self.created, 2)

    def test_unknown_creation_outcome_does_not_retry(self):
        self.mocks[2].side_effect = RuntimeError("timeout")
        with self.assertRaises(RuntimeError):
            importer.resume_import(self.items, self.deps, self.state, self.path)
        with self.assertRaisesRegex(ValueError, "uncertain outcome"):
            importer.resume_import(self.items, self.deps, json.loads(self.path.read_text()), self.path)
        self.assertEqual(self.mocks[2].call_count, 1)

    def test_verification_detects_changed_field(self):
        self.assertEqual(importer.resume_import(self.items, self.deps, self.state, self.path), [])
        self.remote["S01"]["projectItems"]["nodes"][0]["points"] = {"number": 5}
        self.assertIn("S01: points mismatch", importer.verify_import(self.items, self.deps, self.state))
        with self.assertRaisesRegex(ValueError, "refusing to overwrite"):
            importer.resume_import(self.items, self.deps, self.state, self.path)

    def test_all_64_source_items_and_relationships(self):
        with (importer.ROOT / "Hogwarts_Houses_Jira_Import.csv").open(encoding="utf-8-sig", newline="") as f:
            raw = list(csv.reader(f))
        workbook = openpyxl.load_workbook(importer.ROOT / "Hogwarts_Houses_Product_Backlog.xlsx", data_only=True)
        rows, source, numeric, dependencies = importer.checked_rows(raw, workbook)
        from collections import defaultdict
        tests = defaultdict(list)
        for row in list(workbook["Test cases"].values)[5:]:
            if row[1] and row[2]:
                tests[str(row[2])].append(f"- {row[1]} ({row[3]}, {row[8]}): {row[6]} Expected: {row[7]}")
        self.items = importer.build_items(rows, source, numeric, tests)
        self.state["labels"] = {name: name for name in ("Epic", "Story", "Task", "Subtask", "Original", "Proposed")}
        self.assertEqual(importer.resume_import(self.items, dependencies, self.state, self.path), [])
        self.assertEqual(self.created, 64)
        self.assertEqual(sum(bool(x["parent"]) for x in self.remote.values()), 57)
        self.assertEqual(sum(len(x["blockedBy"]["nodes"]) for x in self.remote.values()), 41)
        self.assertEqual(importer.resume_import(self.items, dependencies, self.state, self.path), [])
        self.assertEqual(self.created, 64)

    def test_apply_cli_uses_checkpoint_and_report_with_mocked_remote(self):
        report = Path(self.tmp.name) / "report.md"
        with mock.patch("sys.argv", ["import_backlog.py", "--apply", "--checkpoint", str(self.path), "--report", str(report)]), \
             mock.patch.object(importer, "resume_import", return_value=[]) as resume:
            importer.main()
        self.assertTrue(self.path.exists())
        self.assertIn("Verified: yes", report.read_text())
        self.assertEqual(len(resume.call_args.args[0]), 64)

    @mock.patch.object(importer, "mutation")
    def test_mutation_wrappers(self, mutation):
        for patcher in reversed(self.patchers):
            patcher.stop()
        mutation.side_effect = [{"label": {"id": "l", "name": "Epic"}}, {"issue": {"id": "i"}}, {"item": {"id": "p"}}, {}, {}, {}]
        self.assertEqual(importer.create_label("r", "Epic", [])["id"], "l")
        self.assertEqual(importer.create_issue("r", {"title": "x", "body": "b"}, ["l"])["id"], "i")
        self.assertEqual(importer.add_issue_to_project("i"), "p")
        importer.update_project_field("p", "f", {"number": 3})
        importer.link_sub_issue("a", "b")
        importer.link_dependency("b", "a")
        self.assertEqual(mutation.call_count, 6)


if __name__ == "__main__":
    unittest.main()

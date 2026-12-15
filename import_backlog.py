#!/usr/bin/env python3
"""Prepare or resume the Hogwarts backlog import.

Requires openpyxl and an authenticated gh CLI. Never reads or stores tokens.
"""
import argparse
import collections
import csv
import datetime
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent
REPO = "imac1/hogwarts-houses-1-java"
PROJECT_ID = "PVT_kwHOANRltM4Bv5jF"
CHECKPOINT = ROOT / ".backlog-import-checkpoint.json"


def graphql(query, variables=None, *, write=False):
    """Use gh's stored credentials; do not retry mutations with uncertain outcomes."""
    payload = json.dumps({"query": query, "variables": variables or {}})
    for attempt in range(4 if not write else 1):
        result = subprocess.run(["gh", "api", "graphql", "--input", "-"], input=payload,
                                text=True, capture_output=True)
        if result.returncode == 0:
            data = json.loads(result.stdout)
            if data.get("errors"):
                raise RuntimeError("GitHub GraphQL error: " + json.dumps(data["errors"]))
            return data["data"]
        transient = any(s in result.stderr.lower() for s in
                        ("rate limit", "http 429", "http 502", "http 503", "http 504", "connection reset", "timed out"))
        if write or not transient or attempt == 3:
            raise RuntimeError("GitHub API request failed; outcome may be unknown: " + result.stderr.strip())
        time.sleep(2 ** attempt)


def mutation(name, input_type, payload, selection):
    query = f"mutation($input:{input_type}!){{{name}(input:$input){{{selection}}}}}"
    return graphql(query, {"input": payload}, write=True)[name]


def save_checkpoint(state, path=CHECKPOINT):
    """Atomically persist recovery state; no credentials are included."""
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, path)


def create_label(repository_id, name, existing):
    found = [x for x in existing if x["name"].casefold() == name.casefold()]
    if len(found) > 1:
        raise ValueError(f"Ambiguous label: {name}")
    if found:
        return found[0]
    return mutation("createLabel", "CreateLabelInput", {"repositoryId": repository_id,
                    "name": name, "color": "6E7781"}, "label{id name}")["label"]


def create_issue(repository_id, item, label_ids):
    return mutation("createIssue", "CreateIssueInput", {"repositoryId": repository_id,
                    "title": item["title"], "body": item["body"], "labelIds": label_ids},
                    "issue{id number url title body}")["issue"]


def add_issue_to_project(issue_id):
    return mutation("addProjectV2ItemById", "AddProjectV2ItemByIdInput",
                    {"projectId": PROJECT_ID, "contentId": issue_id}, "item{id}")["item"]["id"]


def update_project_field(item_id, field_id, value):
    return mutation("updateProjectV2ItemFieldValue", "UpdateProjectV2ItemFieldValueInput",
                    {"projectId": PROJECT_ID, "itemId": item_id, "fieldId": field_id,
                     "value": value}, "projectV2Item{id}")


def link_sub_issue(parent_id, child_id):
    return mutation("addSubIssue", "AddSubIssueInput", {"issueId": parent_id,
                    "subIssueId": child_id, "replaceParent": False}, "issue{id}")


def link_dependency(blocked_id, blocker_id):
    return mutation("addBlockedBy", "AddBlockedByInput", {"issueId": blocked_id,
                    "blockingIssueId": blocker_id}, "issue{id}")


CONFIG_QUERY = '''query {
 repository(owner:"imac1",name:"hogwarts-houses-1-java") { id
   labels(first:100) { nodes { id name } pageInfo { hasNextPage } } }
 user(login:"imac1") { projectV2(number:1) { id fields(first:100) {
   nodes { __typename ... on ProjectV2FieldCommon { id name }
     ... on ProjectV2Field { dataType }
     ... on ProjectV2SingleSelectField { options { id name color description } }
     ... on ProjectV2IterationField { configuration {
       iterations { id title startDate duration } completedIterations { id title startDate duration }
     } } } pageInfo { hasNextPage } } } } }'''


def get_configuration():
    data = graphql(CONFIG_QUERY)
    repo, project = data["repository"], data["user"]["projectV2"]
    if not repo or not project or project["id"] != PROJECT_ID:
        raise ValueError("Repository or expected project not found")
    if repo["labels"]["pageInfo"]["hasNextPage"] or project["fields"]["pageInfo"]["hasNextPage"]:
        raise ValueError("Configuration exceeds one page; refusing incomplete inventory")
    return repo, project


def setup_configuration(state, path):
    """Reuse existing fields and labels; stop on incompatible existing fields."""
    repo, project = get_configuration()
    for name in ("Epic", "Story", "Task", "Subtask", "Bug", "Original", "Proposed"):
        label = create_label(repo["id"], name, repo["labels"]["nodes"])
        if label not in repo["labels"]["nodes"]:
            repo["labels"]["nodes"].append(label)
        state.setdefault("labels", {})[name] = label["id"]
        save_checkpoint(state, path)
    fields = {f["name"]: f for f in project["fields"]["nodes"]}
    if len(fields) != len(project["fields"]["nodes"]):
        raise ValueError("Duplicate project field names")
    if fields.get("Status", {}).get("__typename") != "ProjectV2SingleSelectField":
        raise ValueError("Existing Status field is missing or incompatible")
    required_status = {"Backlog", "Ready for Development", "In Progress", "Code Review", "QA Testing", "Blocked", "Done"}
    if not required_status.issubset({o["name"] for o in fields["Status"]["options"]}):
        raise ValueError("Status field is missing requested options")
    priorities = [("P0 - Critical", "RED"), ("P1 - High", "ORANGE"), ("P2 - Medium", "YELLOW"), ("P3 - Low", "BLUE")]
    if "Priority" not in fields:
        mutation("createProjectV2Field", "CreateProjectV2FieldInput", {"projectId": PROJECT_ID, "name": "Priority", "dataType": "SINGLE_SELECT", "singleSelectOptions": [{"name": n, "color": c, "description": ""} for n, c in priorities]}, "projectV2Field{... on ProjectV2FieldCommon{id}}")
        save_checkpoint(state, path)
        repo, project = get_configuration(); fields = {f["name"]: f for f in project["fields"]["nodes"]}
    priority = fields["Priority"]
    if priority["__typename"] != "ProjectV2SingleSelectField":
        raise ValueError("Existing Priority field is not single-select")
    options = priority["options"]
    missing = [(n, c) for n, c in priorities if n not in {o["name"] for o in options}]
    if missing:
        values = [{"id": o["id"], "name": o["name"], "color": o["color"], "description": o["description"] or ""} for o in options]
        values += [{"name": n, "color": c, "description": ""} for n, c in missing]
        mutation("updateProjectV2Field", "UpdateProjectV2FieldInput", {"fieldId": priority["id"], "singleSelectOptions": values}, "projectV2Field{... on ProjectV2FieldCommon{id}}")
        save_checkpoint(state, path)
    if "Story Points" not in fields:
        mutation("createProjectV2Field", "CreateProjectV2FieldInput", {"projectId": PROJECT_ID, "name": "Story Points", "dataType": "NUMBER"}, "projectV2Field{... on ProjectV2FieldCommon{id}}")
        save_checkpoint(state, path)
    elif fields["Story Points"].get("dataType") != "NUMBER":
        raise ValueError("Existing Story Points field is not numeric")
    if "Sprint" not in fields:
        start = datetime.date(2026, 12, 15)
        iterations = [{"title": f"Sprint {i+1}", "startDate": str(start + datetime.timedelta(days=i*14)), "duration": 14} for i in range(8)]
        mutation("createProjectV2Field", "CreateProjectV2FieldInput", {"projectId": PROJECT_ID, "name": "Sprint", "dataType": "ITERATION", "iterationConfiguration": {"startDate": str(start), "duration": 14, "iterations": iterations}}, "projectV2Field{... on ProjectV2FieldCommon{id}}")
        save_checkpoint(state, path)
    _, project = get_configuration()
    fields = {f["name"]: f for f in project["fields"]["nodes"]}
    if fields["Sprint"]["__typename"] != "ProjectV2IterationField":
        raise ValueError("Existing Sprint field is not an iteration field")
    iterations = fields["Sprint"]["configuration"]
    all_iterations = iterations["iterations"] + iterations["completedIterations"]
    for i in range(8):
        matches = [it for it in all_iterations if it["title"] == f"Sprint {i+1}"]
        expected = str(datetime.date(2026, 12, 15) + datetime.timedelta(days=14*i))
        if len(matches) != 1 or matches[0]["startDate"] != expected or matches[0]["duration"] != 14:
            raise ValueError(f"Sprint {i+1} has missing or incompatible dates")
    return repo, fields


DETAIL_QUERY = '''query($id:ID!) { node(id:$id) { ... on Issue {
 id title body url parent { id } labels(first:100) { nodes { id name } pageInfo { hasNextPage } }
 blockedBy(first:100) { nodes { id } pageInfo { hasNextPage } }
 projectItems(first:100) { nodes { id project { id }
   status:fieldValueByName(name:"Status") { ... on ProjectV2ItemFieldSingleSelectValue { optionId name } }
   priority:fieldValueByName(name:"Priority") { ... on ProjectV2ItemFieldSingleSelectValue { optionId name } }
   points:fieldValueByName(name:"Story Points") { ... on ProjectV2ItemFieldNumberValue { number } }
   sprint:fieldValueByName(name:"Sprint") { ... on ProjectV2ItemFieldIterationValue { iterationId title } }
 } pageInfo { hasNextPage } } } } }'''


def issue_details(issue_id):
    issue = graphql(DETAIL_QUERY, {"id": issue_id})["node"]
    if not issue:
        raise ValueError(f"Issue no longer exists: {issue_id}")
    for key in ("labels", "blockedBy", "projectItems"):
        if issue[key]["pageInfo"]["hasNextPage"]:
            raise ValueError(f"Issue {issue['url']} has too many {key}; cannot safely inspect")
    return issue


def inventory():
    issues = gh("issue", "list", "--repo", REPO, "--state", "all", "--limit", "1000", "--json", "id,number,title,body,url")
    if len(issues) >= 1000:
        raise ValueError("Issue inventory may be truncated")
    found = {}
    for issue in issues:
        for bid in re.findall(r"(?m)^Backlog ID: (\S+)\s*$", issue.get("body") or ""):
            if bid in found:
                raise ValueError(f"Multiple issues already claim backlog ID {bid}")
            found[bid] = issue
    return found


def build_items(rows, source, numeric_ids, tests):
    items = {}
    for bid, row in rows:
        body = row[4]
        if tests[bid]:
            body += "\n\n## Test cases\n\n" + "\n".join(tests[bid])
        body += f"\n\n<!-- hogwarts-backlog-import:{bid} -->"
        items[bid] = {"id": bid, "title": row[3], "body": body,
                      "parent": numeric_ids.get(row[2]), "type": row[1].replace("-", ""),
                      "scope": source[bid][3], "priority": {"Highest": "P0 - Critical", "High": "P1 - High", "Medium": "P2 - Medium"}[row[5]],
                      "points": float(row[6]) if row[6] else None, "sprint": source[bid][7]}
    return items


def project_item(detail):
    matches = [p for p in detail["projectItems"]["nodes"] if p["project"]["id"] == PROJECT_ID]
    if len(matches) > 1:
        raise ValueError(f"Duplicate project entries for {detail['url']}")
    return matches[0] if matches else None


def perform(state, path, operation, call):
    """Record intent before a write; an interruption forces state reconciliation."""
    state["pending"] = operation
    save_checkpoint(state, path)
    result = call()
    state["pending"] = None
    state.setdefault("operations", []).append(operation)
    save_checkpoint(state, path)
    return result


def resume_import(items, dependencies, state, path=CHECKPOINT):
    """Resume from GitHub's current state and the local ownership checkpoint."""
    found = inventory()
    # Never adopt or mutate a pre-existing user issue. A pending create can be
    # recovered only if its complete body/title match the attempted creation.
    owned = state.setdefault("issues", {})
    pending = state.get("pending") or ""
    for bid, item in items.items():
        if bid not in found:
            if bid in owned:
                raise ValueError(f"Checkpoint issue {bid} is missing; refusing to recreate")
            if pending == f"create issue {bid}":
                raise ValueError(f"Creation of {bid} has an uncertain outcome and no issue is visible; inspect GitHub before clearing the pending checkpoint entry")
            continue
        issue = found[bid]
        if bid in owned and owned[bid]["id"] != issue["id"]:
            raise ValueError(f"Checkpoint conflict for {bid}")
        if bid not in owned:
            if pending == f"create issue {bid}" and issue["title"] == item["title"] and issue["body"] == item["body"]:
                owned[bid] = {"id": issue["id"], "url": issue["url"]}
                state["pending"] = None
                save_checkpoint(state, path)
            else:
                state.setdefault("skipped", {})[bid] = issue["url"]
    if state.get("skipped"):
        save_checkpoint(state, path)
        raise ValueError("Existing unmanaged backlog issues were skipped; importing them would modify existing issues")
    repo, fields = setup_configuration(state, path)
    for bid, item in items.items():
        if bid not in owned:
            labels = [state["labels"][item["type"]], state["labels"][item["scope"]]]
            state["pending"] = f"create issue {bid}"
            save_checkpoint(state, path)
            issue = create_issue(repo["id"], item, labels)
            owned[bid] = {"id": issue["id"], "url": issue["url"]}
            state.setdefault("operations", []).append(state["pending"])
            state["pending"] = None
            save_checkpoint(state, path)
    for bid, item in items.items():
        detail = issue_details(owned[bid]["id"])
        project = project_item(detail)
        if not project:
            perform(state, path, f"add project item {bid}", lambda: add_issue_to_project(detail["id"]))
            detail = issue_details(detail["id"]); project = project_item(detail)
        if not project:
            raise ValueError(f"Project item not visible for {bid}")
        options = {o["name"]: o["id"] for o in fields["Status"]["options"]}
        priorities = {o["name"]: o["id"] for o in fields["Priority"]["options"]}
        cfg = fields["Sprint"]["configuration"]
        iterations = {it["title"]: it["id"] for it in cfg["iterations"] + cfg["completedIterations"]}
        desired = [("status", "Status", "optionId", options["Backlog"], "singleSelectOptionId"),
                   ("priority", "Priority", "optionId", priorities[item["priority"]], "singleSelectOptionId")]
        if item["points"] is not None:
            desired.append(("points", "Story Points", "number", item["points"], "number"))
        if item["sprint"]:
            desired.append(("sprint", "Sprint", "iterationId", iterations[item["sprint"]], "iterationId"))
        for key, name, prop, value, input_name in desired:
            operation = f"set {name} {bid}"
            if (project.get(key) or {}).get(prop) != value:
                if operation in state.get("operations", []):
                    raise ValueError(f"{bid}: {name} changed after import; refusing to overwrite it")
                perform(state, path, operation, lambda: update_project_field(project["id"], fields[name]["id"], {input_name: value}))
            elif operation not in state.get("operations", []):
                # The value may already have been set by a previous request
                # whose response was lost, or by a project automation.
                state.setdefault("operations", []).append(operation)
                save_checkpoint(state, path)
        if item["parent"]:
            parent_id = owned[item["parent"]]["id"]
            if detail["parent"] and detail["parent"]["id"] != parent_id:
                raise ValueError(f"Unexpected existing parent for {bid}")
            if not detail["parent"]:
                perform(state, path, f"link parent {item['parent']} {bid}", lambda: link_sub_issue(parent_id, detail["id"]))
        blockers = {b["id"] for b in detail["blockedBy"]["nodes"]}
        for predecessor, successor in sorted(dependencies):
            if successor == bid and owned[predecessor]["id"] not in blockers:
                perform(state, path, f"link dependency {predecessor} {bid}", lambda: link_dependency(detail["id"], owned[predecessor]["id"]))
    return verify_import(items, dependencies, state)


def verify_import(items, dependencies, state):
    errors = []
    owned = state.get("issues", {})
    found = inventory()
    if set(owned) != set(items):
        errors.append("Checkpoint does not contain all 64 backlog IDs")
    for bid, item in items.items():
        if bid not in owned:
            continue
        if bid not in found or found[bid]["id"] != owned[bid]["id"]:
            errors.append(f"{bid}: issue missing or duplicate identity")
            continue
        detail = issue_details(owned[bid]["id"])
        if detail["title"] != item["title"] or detail["body"] != item["body"]:
            errors.append(f"{bid}: title or body differs from source")
        names = {label["name"].casefold() for label in detail["labels"]["nodes"]}
        if not {item["type"].casefold(), item["scope"].casefold()} <= names:
            errors.append(f"{bid}: required labels missing")
        actual_parent = (detail["parent"] or {}).get("id")
        expected_parent = owned.get(item["parent"], {}).get("id") if item["parent"] else None
        if actual_parent != expected_parent:
            errors.append(f"{bid}: parent mismatch")
        expected_blockers = {owned[a]["id"] for a, b in dependencies if b == bid and a in owned}
        actual_blockers = {b["id"] for b in detail["blockedBy"]["nodes"]}
        if not expected_blockers <= actual_blockers:
            errors.append(f"{bid}: missing dependencies")
        project = project_item(detail)
        if not project:
            errors.append(f"{bid}: missing project item")
            continue
        for key, prop, expected in (("status", "name", "Backlog"), ("priority", "name", item["priority"]),
                                    ("points", "number", item["points"]), ("sprint", "title", item["sprint"])):
            if (project.get(key) or {}).get(prop) != expected:
                errors.append(f"{bid}: {key} mismatch")
    return errors


def write_import_report(path, state, errors, items=None, dependencies=()):
    lines = ["# GitHub backlog import report", "", f"Verified: {'yes' if not errors else 'no'}", "", "## Issues", ""]
    lines.extend(f"- {bid}: {value['url']}" for bid, value in sorted(state.get("issues", {}).items()))
    lines += ["", "## Completed operations", ""]
    lines.extend(f"- {operation}" for operation in state.get("operations", []))
    lines += ["", "## Planned relationships", ""]
    for bid, item in (items or {}).items():
        if item["parent"]:
            lines.append(f"- Parent {item['parent']} → child {bid}")
    lines.extend(f"- {a} blocks {b}" for a, b in sorted(dependencies))
    lines += ["", "## Skipped existing issues", ""]
    lines.extend(f"- {bid}: {url}" for bid, url in sorted(state.get("skipped", {}).items()))
    lines += ["", "## Errors and outstanding work", ""]
    lines.extend(f"- {error}" for error in errors)
    if state.get("errors"):
        lines += ["", "## Previous failures", ""]
        lines.extend(f"- {error}" for error in state["errors"])
    if state.get("pending"):
        lines.append(f"- Uncertain operation to reconcile on resume: {state['pending']}")
    lines += ["- Project views and workflow changes require separate review and may require manual configuration."]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def gh(*args):
    # This helper is for read-only commands only. Mutations need independent
    # reconciliation because retrying a timed-out create can make duplicates.
    for attempt in range(4):
        result = subprocess.run(["gh", *args], text=True, capture_output=True)
        if result.returncode == 0:
            return json.loads(result.stdout)
        message = result.stderr.lower()
        transient = any(s in message for s in ("rate limit", "http 429", "http 502", "http 503", "http 504", "connection reset", "timed out"))
        if not transient or attempt == 3:
            raise RuntimeError(f"GitHub read failed: {result.stderr.strip()}")
        time.sleep(2 ** attempt)


def checked_rows(raw, workbook):
    """Cross-check import columns and workbook metadata before writing."""
    source = {str(r[1]): r for r in list(workbook["Backlog"].values)[5:] if r[1]}
    if len(source) != 64:
        raise ValueError("Workbook must contain 64 unique backlog IDs")
    rows, by_id, numeric = [], {}, {}
    for row in raw[1:]:
        if len(row) != 10:
            raise ValueError("Unexpected CSV column count")
        match = re.search(r"(?m)^Backlog ID: (\S+)\s*$", row[4])
        if not match:
            raise ValueError(f"Missing backlog ID in CSV row {row[0]}")
        bid = match.group(1)
        if bid in by_id or row[0] in numeric or bid not in source:
            raise ValueError(f"Duplicate or unmatched backlog ID: {bid}")
        by_id[bid], numeric[row[0]] = row, bid
        rows.append((bid, row))
    if len(rows) != 64 or set(by_id) != set(source):
        raise ValueError("CSV and workbook do not reconcile to 64 unique backlog IDs")
    for bid, row in rows:
        wb = source[bid]
        parent = numeric.get(row[2], "")
        if row[2] and not parent:
            raise ValueError(f"Missing parent for {bid}")
        for label, actual, expected in (
            ("type", row[1], str(wb[2])), ("summary", row[3], str(wb[5])),
            ("parent", parent, str(wb[4] or "")), ("priority", row[5], str(wb[6])),
            ("points", row[6], str(wb[8] or "")), ("scope", row[7], str(wb[3]).lower()),
        ):
            if actual != expected:
                raise ValueError(f"{bid}: CSV {label} {actual!r} differs from workbook {expected!r}")
        if row[1] in ("Epic", "Sub-task") and row[6]:
            raise ValueError(f"{bid}: epics and subtasks must not carry points")
        if f"Planned sprint: {wb[7] or 'N/A'}" not in row[4]:
            raise ValueError(f"{bid}: planned sprint mismatch")
        if f"Scope: {wb[3]}" not in row[4]:
            raise ValueError(f"{bid}: description scope mismatch")
        if row[9].lower() != "hh-" + bid.lower().replace(".", "-"):
            raise ValueError(f"{bid}: stable ID label mismatch")
    if sum(float(r[6] or 0) for _, r in rows) != 87:
        raise ValueError("Estimates do not reconcile to 87 points")
    dependencies = set()
    for row in list(workbook["Dependencies"].values)[5:]:
        if row[1]:
            edge = (str(row[1]), str(row[2]))
            if edge[0] not in by_id or edge[1] not in by_id or edge in dependencies:
                raise ValueError(f"Invalid or duplicate dependency: {edge}")
            dependencies.add(edge)
    for bid, _ in rows:
        expected = set(re.split(r"\s*;\s*", str(source[bid][9]))) if source[bid][9] else set()
        actual = {a for a, b in dependencies if b == bid}
        if expected != actual:
            raise ValueError(f"{bid}: workbook dependency list and dependency sheet disagree")
    return rows, source, numeric, dependencies


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--apply", action="store_true", help="Create and configure issues on GitHub")
    parser.add_argument("--report", help="Report output path")
    parser.add_argument("--checkpoint", default=str(CHECKPOINT), help="Local recovery checkpoint path")
    args = parser.parse_args()
    if not args.report:
        args.report = "backlog_import_report.md" if args.apply else "backlog_dry_run.md"
    with (ROOT / "Hogwarts_Houses_Jira_Import.csv").open(encoding="utf-8-sig", newline="") as f:
        raw = list(csv.reader(f))
    workbook = openpyxl.load_workbook(ROOT / "Hogwarts_Houses_Product_Backlog.xlsx", data_only=True)
    tests = collections.defaultdict(list)
    for row in list(workbook["Test cases"].values)[5:]:
        if row[1] and row[2]:
            tests[str(row[2])].append(f"- {row[1]} ({row[3]}, {row[8]}): {row[6]} Expected: {row[7]}")
    rows, source, numeric_ids, dependencies = checked_rows(raw, workbook)
    if args.apply:
        items = build_items(rows, source, numeric_ids, tests)
        digest = hashlib.sha256(json.dumps({"items": items, "dependencies": sorted(dependencies)}, sort_keys=True).encode()).hexdigest()
        checkpoint = Path(args.checkpoint)
        state = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.exists() else {"source_sha256": digest, "repository": REPO, "project": PROJECT_ID}
        if state.get("source_sha256") != digest or state.get("repository") != REPO or state.get("project") != PROJECT_ID:
            raise ValueError("Checkpoint does not match these source files, repository and project")
        save_checkpoint(state, checkpoint)
        try:
            errors = resume_import(items, dependencies, state, checkpoint)
        except Exception as exc:
            errors = [f"{type(exc).__name__}: {exc}"]
            state.setdefault("errors", []).append(errors[0])
            save_checkpoint(state, checkpoint)
        write_import_report(args.report, state, errors, items, dependencies)
        if errors:
            raise SystemExit(f"Import incomplete. See {args.report}; resume with the same checkpoint.")
        print(f"Import verified: {len(items)} issues. Report: {args.report}")
        return
    issues = gh("issue", "list", "--repo", REPO, "--state", "all", "--limit", "1000", "--json", "number,title,body,url")
    if len(issues) >= 1000:
        raise ValueError("Issue inventory may be truncated; refusing incomplete duplicate check")
    fields = gh("project", "field-list", "1", "--owner", "imac1", "--format", "json", "--limit", "100")["fields"]
    start = datetime.date(2026, 12, 15)
    schedule = [f"- Sprint {i + 1}: {start + datetime.timedelta(days=14*i)} to {start + datetime.timedelta(days=14*i+13)}" for i in range(8)]
    lines = ["# GitHub backlog import: dry-run", "", "No GitHub changes were made.",
             f"Existing repository issues: {len(issues)}. Project fields: " + ", ".join(f['name'] for f in fields),
             "", "Proposed priority mapping: Highest → P0, High → P1, Medium → P2. All items → Backlog.",
             f"Subtasks and epics have no points. {len(dependencies)} native blocking dependencies are planned.",
             "Issue bodies below are proposed public content.", "", "## Confirmed sprint schedule", "", *schedule, ""]
    duplicates = []
    for bid, row in rows:
        matches = [i for i in issues if re.search(r"(?m)^Backlog ID: " + re.escape(bid) + r"\s*$", i.get("body") or "")]
        if matches:
            duplicates.append((bid, matches))
            if len(matches) > 1:
                raise ValueError(f"Multiple issues already claim backlog ID {bid}; resolve before importing")
        parent = numeric_ids.get(row[2], "None") if row[2] else "None"
        if row[2] and parent == "None":
            raise ValueError(f"Missing parent for {bid}")
        wb = source[bid]
        if str(wb[5]) != row[3] or str(wb[4] or "") != ("" if parent == "None" else parent):
            raise ValueError(f"CSV/workbook mismatch for {bid}")
        lines += [f"## {bid}: {row[3]}", "", f"Type: {row[1]} | Parent: {parent} | Priority: {row[5]} | Points: {row[6] or 'none'} | Sprint: {wb[7] or 'none'}", "", row[4], ""]
        if tests[bid]:
            lines += ["### Test cases", "", *tests[bid], ""]
        if matches:
            lines += ["Existing ID match(es): " + ", ".join(i['url'] for i in matches), ""]
    lines += ["## Duplicate matches", "", f"{len(duplicates)} stable IDs match existing issues.", "", "## Remaining work", "", "- Implement and validate the actual importer and idempotent recovery before execution.", "- Configure the empty Priority field, a number field for Story Points, and an iteration field with the eight dated sprints above.", "- Obtain project write authorization and determine API support for view configuration and workflows.", "- Review all proposed public issue bodies."]
    Path(args.report).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Dry-run: {len(rows)} items, {len(duplicates)} stable-ID matches, {len(dependencies)} dependencies, {sum(len(v) for v in tests.values())} tests, 87 points. Report: {args.report}")


if __name__ == "__main__":
    main()

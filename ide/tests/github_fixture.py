"""An invented GitHub account that answers at the boundary of the ``gh`` process.

Same shapes as the real API. No network, no token and no repository of anyone.
"""
import json
from datetime import datetime, timedelta, timezone

from core.processes import ProcessOutput

NOW = datetime.now(timezone.utc).replace(microsecond=0)
SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9001122334"


def past(**delta):
    # Measured when asked: with the import time, a slow run read one minute more.
    return (datetime.now(timezone.utc).replace(microsecond=0) - timedelta(**delta)).isoformat().replace("+00:00", "Z")


def pull(number, title, *, repo="Fixture/faro", ci="SUCCESS", state="OPEN", head="feat/luz", author="Fixture", hours=2, **extra):
    node = {"number": number, "title": title, "isDraft": False, "state": state, "updatedAt": past(hours=hours), "createdAt": past(days=2),
            "reviewDecision": None, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "headRefName": head, "baseRefName": "main",
            "isCrossRepository": False, "viewerDidAuthor": author == "Fixture", "author": {"login": author},
            "repository": {"nameWithOwner": repo}, "comments": {"totalCount": 2},
            "commits": {"nodes": [{"commit": {"oid": SHA, "statusCheckRollup": {"state": ci} if ci else None}}]}}
    return node | extra


def issue(number, title, *, repo="Fixture/faro", state="OPEN", labels=(), hours=5, author="marea"):
    return {"number": number, "title": title, "state": state, "updatedAt": past(hours=hours), "author": {"login": author},
            "repository": {"nameWithOwner": repo}, "comments": {"totalCount": 3},
            "labels": {"nodes": [{"name": name, "color": color} for name, color in labels]}}


def calendar():
    weeks, day = [], NOW.date() - timedelta(days=364)
    day -= timedelta(days=(day.weekday() + 1) % 7)
    level = ("NONE", "FIRST_QUARTILE", "SECOND_QUARTILE", "THIRD_QUARTILE", "FOURTH_QUARTILE")
    while day <= NOW.date():
        days = []
        for _ in range(7):
            if day <= NOW.date():
                seed = (day.toordinal() * 7919) % 101
                step = (day.toordinal() - NOW.date().toordinal() + 365) / 365
                strength = 1 + (seed + int(step * 40)) % 4 if step > 0.72 else (0 if seed < 62 - step * 45 else 1 + seed % 4)
                days.append({"date": day.isoformat(), "contributionCount": strength * 9, "contributionLevel": level[strength]})
            day += timedelta(days=1)
        weeks.append({"contributionDays": days})
    return {"totalContributions": sum(d["contributionCount"] for w in weeks for d in w["contributionDays"]), "weeks": weeks}


REPOS = [("faro", "La aldea, el faro y su haz de luz", "Python", "#3572A5", 3, 2, "FAILURE", 0.1),
         ("marea", "Sincroniza carpetas sin servidor", "Zig", "#ec915c", 1, 0, "SUCCESS", 3),
         ("bahia", "Mapa visual de un proyecto", "TypeScript", "#3178c6", 0, 4, "SUCCESS", 9),
         ("brujula", "Encuentra código por lo que hace", "Rust", "#dea584", 0, 0, "PENDING", 26),
         ("ancla", "", "Swift", "#F05138", 0, 1, "", 70), ("vela", "Plantillas de tienda", "HTML", "#e34c26", 0, 0, "", 300),
         ("bitacora", "Notas de cada sesión", "Python", "#3572A5", 0, 0, "SUCCESS", 900)]


def repository(row, index):
    name, text, language, color, pulls, issues, _ci, hours = row
    return {"nameWithOwner": "Fixture/" + name, "description": text, "isPrivate": index in {3, 6}, "isArchived": name == "vela", "isFork": False,
            "pushedAt": past(hours=hours), "stargazerCount": 8 if index == 0 else 0, "primaryLanguage": {"name": language, "color": color},
            "defaultBranchRef": {"name": "main", "target": {"oid": SHA}}, "pullRequests": {"totalCount": pulls}, "issues": {"totalCount": issues}}


PULLS = [pull(42, "El haz ilumina la carpeta que toca el agente", ci="FAILURE", head="feat/haz"),
         pull(41, "Nieve solo en diciembre", ci="PENDING", hours=5, head="feat/nieve", author="marea"),
         pull(39, "Puerto pesquero", ci="SUCCESS", hours=30, head="feat/puerto")]
ISSUES = [issue(17, "El gato tapa el botón de enviar en ventanas angostas", labels=(("bug", "d73a4a"), ("ui", "4cc9f0"))),
          issue(12, "Guardar el nivel de animaciones por proyecto", labels=(("idea", "a2eeef"),), hours=80)]

CHECKS = [("Tests (Linux)", "CI", "FAILURE", 91), ("Tests (macOS)", "CI", "SUCCESS", 91), ("Tests (Windows)", "CI", "SUCCESS", 91),
          ("Lint", "CI", "SUCCESS", 91), ("Paquete", "Release", "SKIPPED", 92)]

DIFF = """diff --git a/faro/haz.py b/faro/haz.py
index 1111111..2222222 100644
--- a/faro/haz.py
+++ b/faro/haz.py
@@ -8,6 +8,9 @@ class Haz:
     def girar(self, casa):
-        self.destino = casa
+        if casa is None:
+            return self.descansar()
+        self.destino = casa.puerta
         self.reloj.empezar()
diff --git a/pruebas/test_haz.py b/pruebas/test_haz.py
new file mode 100644
index 0000000..3333333
--- /dev/null
+++ b/pruebas/test_haz.py
@@ -0,0 +1,3 @@
+def test_el_haz_llega_a_la_puerta():
+    haz = Haz()
+    assert haz.girar(CASA) == CASA.puerta
"""

LOG = "\n".join("2026-12-23T04:05:09.1234567Z " + row for row in (
    "##[group]Run pytest -q", "............F....", "##[endgroup]", "    def test_el_haz_llega_a_la_puerta():",
    ">       assert haz.girar(CASA) == CASA.puerta", "E       AssertionError: assert None == Point(4, 2)",
    "FAILED pruebas/test_haz.py::test_el_haz_llega_a_la_puerta", "##[error]Process completed with exit code 1.", "Post job cleanup."))
LOG_STEPS = [("Instalar", "success", "2026-12-23T04:05:01Z", "2026-12-23T04:05:08Z"),
             ("Run tests", "failure", "2026-12-23T04:05:09Z", "2026-12-23T04:05:09Z")]

README = "# Faro\n\nLa aldea que enseña lo que hace tu agente.\n\n- Un reloj para todo\n- Nada de RAM de más\n\n```bash\nfaro abrir .\n```\n"


class FakeGh:
    """Replaces ``GitHubHub._run``. ``calls`` keeps every argv; ``deny`` makes the matching ones fail."""

    def __init__(self, login="Fixture"):
        self.login, self.calls, self.deny = login, [], ()
        # Branch protection of main: two required checks, one approval, admins may bypass.
        self.protection = {"required_status_checks": {"strict": False, "contexts": ["Tests (Linux)", "Lint"]},
                           "required_pull_request_reviews": {"required_approving_review_count": 1},
                           "required_signatures": {"enabled": False}, "enforce_admins": {"enabled": False},
                           "required_linear_history": {"enabled": False},
                           "required_conversation_resolution": {"enabled": False}}
        self.rulesets = []
        self.emails = [{"email": "fixture@example.invalid", "primary": True, "verified": True, "visibility": "private"}]

    def argv(self):
        return [" ".join(call) for call in self.calls]

    def writes(self):
        return [call for call in self.calls if "-X" in call or call[:2] in (["pr", "merge"], ["pr", "ready"], ["auth", "switch"])]

    async def __call__(self, arguments, *, timeout=40, limit=2_000_000):
        arguments = list(arguments)
        self.calls.append(arguments)
        text = " ".join(arguments)
        if any(word in text for word in self.deny):
            return ProcessOutput(1, b'{"message": "Resource not accessible"}', b"gh: Resource not accessible")
        answer = self.graphql(text) if arguments[:2] == ["api", "graphql"] else self.rest(arguments, text)
        if isinstance(answer, str):
            return ProcessOutput(0, answer.encode(), b"")
        return ProcessOutput(0, json.dumps(answer).encode(), b"")

    def graphql(self, text):
        repos = [repository(row, index) for index, row in enumerate(REPOS)]
        if "contributionCalendar" in text:
            return {"data": {"viewer": {"login": self.login, "name": "Fixture Demo", "contributionsCollection": {"contributionCalendar": calendar()},
                                        "pullRequests": {"totalCount": 2, "nodes": [PULLS[0], PULLS[2]]}}}}
        if "$reviews" in text:
            return {"data": {"reviews": {"issueCount": 0, "nodes": []}, "others": {"issueCount": 1, "nodes": [PULLS[1]]},
                             "assigned": {"issueCount": 1, "nodes": [ISSUES[0]]}, "received": {"issueCount": 2, "nodes": ISSUES}}}
        if "stargazerCount\n    primaryLanguage" in text or "totalCount pageInfo" in text:
            return {"data": {"viewer": {"login": self.login, "repositories": {"totalCount": len(repos), "pageInfo": {"hasNextPage": False}, "nodes": repos}}}}
        if "first: 25, after" in text:
            nodes = [{"nameWithOwner": "Fixture/" + row[0], "defaultBranchRef": {"target": {"statusCheckRollup": {"state": row[6]} if row[6] else None}}} for row in REPOS]
            return {"data": {"viewer": {"repositories": {"pageInfo": {"hasNextPage": False}, "nodes": nodes}}}}
        if "pullRequest(number:" in text:
            nodes = [{"__typename": "CheckRun", "name": name, "status": "COMPLETED", "conclusion": state, "startedAt": past(minutes=50), "completedAt": past(minutes=46),
                      "databaseId": 700 + index, "checkSuite": {"workflowRun": {"databaseId": run, "workflow": {"name": group}}}}
                     for index, (name, group, state, run) in enumerate(CHECKS)]
            nodes.append({"__typename": "StatusContext", "context": "revisión externa", "state": "SUCCESS", "createdAt": past(minutes=40)})
            detail = PULLS[0] | {
                "body": "La luz viaja a la puerta de la casa.\n\n<script>no se ejecuta</script>\n\n![captura](https://evil.invalid/x.png)",
                "additions": 14, "deletions": 1, "changedFiles": 2, "viewerCanUpdate": True, "autoMergeRequest": None,
                "files": {"totalCount": 2, "nodes": [{"path": "faro/haz.py", "additions": 3, "deletions": 1, "changeType": "MODIFIED"}]},
                "reviews": {"nodes": [{"author": {"login": "marea"}, "state": "APPROVED", "body": "", "submittedAt": past(hours=1)}]},
                "thread": {"totalCount": 1, "nodes": [{"author": {"login": "marea"}, "body": "¿Y si la casa **no existe**?", "createdAt": past(hours=3)}]},
                "checks": {"nodes": [{"commit": {"oid": SHA, "statusCheckRollup": {"state": "FAILURE", "contexts": {"totalCount": 6, "nodes": nodes}}}}]}}
            return {"data": {"viewer": {"login": self.login},
                             "repository": {"viewerPermission": "ADMIN", "squashMergeAllowed": True, "mergeCommitAllowed": True, "rebaseMergeAllowed": False,
                                            "autoMergeAllowed": True, "pullRequest": detail}}}
        if "issue(number:" in text:
            return {"data": {"repository": {"viewerPermission": "ADMIN", "issue": ISSUES[0] | {
                "body": "En 1024 px el gato queda encima.", "createdAt": past(days=3), "viewerCanUpdate": True, "viewerDidAuthor": False,
                "thread": {"totalCount": 0, "nodes": []}}}}}
        if "history(first: 50)" in text:
            nodes = [{"oid": SHA[:-1] + str(index), "messageHeadline": title, "committedDate": past(hours=3 * index + 1), "additions": 40, "deletions": 6,
                      "author": {"name": "Fixture", "user": {"login": "Fixture"}}, "statusCheckRollup": {"state": state}}
                     for index, (title, state) in enumerate((("La marea se calma al terminar", "SUCCESS"), ("Primer faro", "FAILURE")))]
            return {"data": {"repository": {"defaultBranchRef": {"name": "main", "target": {"history": {"nodes": nodes}}}}}}
        if "releases(first: 20" in text:
            return {"data": {"repository": {"releases": {"totalCount": 1, "nodes": [
                {"name": "Faro 1.0", "tagName": "v1.0", "isDraft": False, "isPrerelease": False, "isLatest": True, "publishedAt": past(days=9), "author": {"login": "Fixture"},
                 "description": "Primera versión.", "releaseAssets": {"totalCount": 1, "nodes": [{"name": "faro.AppImage", "size": 81_000_000, "downloadCount": 12}]}}]}}}}
        if "languages(first" in text and "name=faro" not in text:
            row = next(index for index, row in enumerate(REPOS) if "name=" + row[0] in text)
            return {"data": {"repository": repository(REPOS[row], row) | {
                "forkCount": 0, "viewerPermission": "ADMIN", "hasIssuesEnabled": True, "autoMergeAllowed": False, "licenseInfo": None, "parent": None,
                "defaultBranchRef": {"name": "main", "target": {"statusCheckRollup": {"state": REPOS[row][6]} if REPOS[row][6] else None}},
                "languages": {"totalSize": 10, "edges": [{"size": 10, "node": {"name": REPOS[row][2], "color": REPOS[row][3]}}]},
                "pullRequests": {"totalCount": 0, "nodes": []}, "issues": {"totalCount": 0, "nodes": []}}}}
        if "languages(first" in text:
            return {"data": {"repository": repository(REPOS[0], 0) | {
                "forkCount": 2, "viewerPermission": "ADMIN", "viewerHasStarred": False, "hasIssuesEnabled": True, "autoMergeAllowed": True, "licenseInfo": {"spdxId": "MIT"},
                "parent": None, "owner": {"login": "Fixture", "avatarUrl": ""}, "watchers": {"totalCount": 4},
                "repositoryTopics": {"nodes": [{"topic": {"name": "agentes"}}]},
                "branches": {"totalCount": 3}, "tags": {"totalCount": 1}, "diskUsage": 2048, "homepageUrl": "",
                "collaborators": {"totalCount": 1, "nodes": [{"login": "Fixture", "avatarUrl": ""}]},
                "releases": {"totalCount": 1, "nodes": [{"name": "Faro 1.0", "tagName": "v1.0", "isPrerelease": False,
                             "publishedAt": past(days=9), "author": {"login": "Fixture"}, "description": "Primera."}]},
                "defaultBranchRef": {"name": "main", "target": {"statusCheckRollup": {"state": "FAILURE"},
                    "history": {"nodes": [{"oid": SHA, "messageHeadline": "La marea se calma", "committedDate": past(hours=1),
                                           "author": {"name": "Fixture", "user": {"login": "Fixture", "avatarUrl": ""}},
                                           "statusCheckRollup": {"state": "SUCCESS"}}]},
                    "tree": {"entries": [{"name": "faro", "type": "tree"}, {"name": "README.md", "type": "blob"}]}}},
                "languages": {"totalSize": 1000, "edges": [{"size": 820, "node": {"name": "Python", "color": "#3572A5"}}, {"size": 180, "node": {"name": "Shell", "color": "#89e051"}}]},
                "pullRequests": {"totalCount": 3, "nodes": PULLS}, "issues": {"totalCount": 2, "nodes": ISSUES}}}}
        if "PullRequestState" in text:
            return {"data": {"repository": {"pullRequests": {"totalCount": 1, "nodes": [pull(30, "Primer pueblo", state="MERGED", hours=400)]}}}}
        if "IssueState" in text:
            return {"data": {"repository": {"issues": {"totalCount": 1, "nodes": [issue(3, "Faltaba la luna", state="CLOSED")]}}}}
        raise AssertionError("consulta sin respuesta: " + text[:200])

    def rest(self, arguments, text):
        if arguments[:2] == ["auth", "status"]:
            return "github.com\n  ✓ Logged in to github.com account Fixture (keyring)\n  - Active account: true\n  - Token: gho_secret\n\n  ✓ Logged in to github.com account otra (keyring)\n  - Active account: false\n"
        if arguments[:2] == ["pr", "diff"] or "vnd.github.diff" in text:
            return DIFF
        if "/contributors" in text:
            return [{"login": "Fixture", "avatar_url": "", "contributions": 42},
                    {"login": "marea", "avatar_url": "", "contributions": 7}]
        if "/readme" in text:
            return README
        if "notifications" in text:
            return [{"repository": {"full_name": "Fixture/faro"}, "reason": "ci_activity", "updated_at": past(hours=1),
                     "subject": {"title": "CI: falló en feat/haz", "type": "CheckSuite", "url": None}},
                    {"repository": {"full_name": "Fixture/faro"}, "reason": "mention", "updated_at": past(hours=6),
                     "subject": {"title": "El gato tapa el botón", "type": "Issue", "url": "https://api.github.com/repos/Fixture/faro/issues/17"}}]
        if "/logs" in text:
            return LOG
        if "/jobs" in text:
            return {"jobs": [{"id": 700, "name": "Tests (Linux)", "status": "completed", "conclusion": "failure", "started_at": past(minutes=50), "completed_at": past(minutes=46),
                              "steps": [{"name": name, "number": number, "status": "completed", "conclusion": state, "started_at": start, "completed_at": end}
                                        for number, (name, state, start, end) in enumerate(LOG_STEPS, 1)]},
                             {"id": 701, "name": "Tests (macOS)", "status": "completed", "conclusion": "success", "started_at": past(minutes=50), "completed_at": past(minutes=40), "steps": []}]}
        run = {"id": 91, "name": "CI", "display_title": "El haz ilumina la carpeta", "status": "completed", "conclusion": "failure", "head_branch": "feat/haz", "event": "pull_request",
               "actor": {"login": "Fixture"}, "run_started_at": past(minutes=50), "updated_at": past(minutes=40), "run_attempt": 1}
        if "/actions/runs?" in text:
            return {"workflow_runs": [run, run | {"id": 90, "conclusion": "success", "display_title": "La marea se calma", "head_branch": "main"}]}
        if "/actions/runs/91" in text and "-X" not in arguments:
            return run
        if "/protection" in text:
            return self.protection
        if "/rulesets" in text:
            return self.rulesets
        if arguments[-1] == "user/emails":
            return self.emails
        if arguments[-1] == "repos/Fixture/faro":
            return {"allow_merge_commit": True, "allow_squash_merge": True, "allow_rebase_merge": False,
                    "squash_merge_commit_title": "COMMIT_OR_PR_TITLE", "squash_merge_commit_message": "COMMIT_MESSAGES",
                    "merge_commit_title": "MERGE_MESSAGE", "merge_commit_message": "PR_TITLE",
                    "delete_branch_on_merge": False, "permissions": {"admin": True}}
        if arguments[-1] == "user":
            return {"login": self.login}
        if "-X" in arguments:
            return {"number": 43}
        return ""

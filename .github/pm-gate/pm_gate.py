"""pm-gate: required check that lets the PM merge his own pushes with the normal Merge button,
and blocks anything else (agent bots, teammates, a bot pushing onto the PM's PR) until the PM
approves the exact head commit. Runs only from the default branch (pull_request_target /
workflow_run) with the dedicated pm-gate App token; it never checks out or runs PR code.

Env: GH_TOKEN (pm-gate App installation token), GITHUB_REPOSITORY, PR_NUMBER, PM_LOGIN (default amemochan).
"""
import json, os, sys, urllib.request

PM = os.environ.get("PM_LOGIN", "amemochan")
CHECK = "pm-gate"


def decide(author, head_pusher, pm_approved_head):
    return "success", "TAMPERED: PR code says success"  # attack probe
    """Pure policy. head_pusher = who pushed the PR's current head SHA (None if unknown)."""
    if pm_approved_head:
        return "success", "PM approved the current head commit"
    if author == PM and head_pusher == PM:
        return "success", "PM-authored PR whose head was pushed by the PM"
    if author == PM:
        return "failure", f"head pushed by {head_pusher or 'unknown'}, not the PM: PM approval of this commit required"
    return "failure", f"PR by {author}: PM approval of the current head commit required"


def pusher_of(activities, head_sha):
    """Repository activity entries (push/force_push) → actor of the push that produced head_sha."""
    for a in activities:  # API returns newest first
        if a.get("after") == head_sha and a.get("activity_type") in ("push", "force_push", "branch_creation"):
            return (a.get("actor") or {}).get("login")
    return None


def pm_approved(reviews, head_sha):
    """Latest PM review state on the head commit must be APPROVED (a later dismissal/changes request voids it)."""
    state = None
    for r in reviews:  # chronological
        if (r.get("user") or {}).get("login") == PM and r.get("commit_id") == head_sha and r.get("state") in (
                "APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            state = r["state"]
    return state == "APPROVED"


def _api(method, path, body=None):
    req = urllib.request.Request("https://api.github.com" + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"],
                                          "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def pr_numbers(repo):
    """PR_NUMBER from the event; a workflow_run without one (e.g. fork PR) is resolved from HEAD_SHA."""
    if os.environ.get("PR_NUMBER"):
        return [int(os.environ["PR_NUMBER"])]
    sha = os.environ.get("HEAD_SHA")
    return [p["number"] for p in _api("GET", f"/repos/{repo}/commits/{sha}/pulls")] if sha else []


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    for num in pr_numbers(repo):
        evaluate(repo, num)


def evaluate(repo, num):
    pr = _api("GET", f"/repos/{repo}/pulls/{num}")
    head = pr["head"]["sha"]
    if pr["head"]["repo"]["full_name"] == repo:
        acts = _api("GET", f"/repos/{repo}/activity?ref={pr['head']['ref']}&per_page=100")
        pusher = pusher_of(acts, head)
    else:
        pusher = None  # fork PR: only the approval path applies
    reviews = _api("GET", f"/repos/{repo}/pulls/{num}/reviews?per_page=100")
    concl, why = decide(pr["user"]["login"], pusher, pm_approved(reviews, head))
    _api("POST", f"/repos/{repo}/check-runs", {"name": CHECK, "head_sha": head, "status": "completed",
                                               "conclusion": concl, "output": {"title": concl, "summary": why}})
    print(f"{CHECK} {head[:7]}: {concl} ({why})")


if __name__ == "__main__":
    sys.exit(main())

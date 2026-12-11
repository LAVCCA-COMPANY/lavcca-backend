"""pm-gate: required check that lets the PM merge his own pushes with the normal Merge button,
and blocks anything else (agent bots, teammates, a bot pushing onto the PM's PR) until the PM
approves the exact head commit. Runs only from the default branch (workflow_run) with the dedicated
pm-gate App token; it never checks out or runs PR code.

Fail-closed: every list is read in full (all pages); a failed, malformed or truncated read posts
`failure`, and if even that cannot be posted the run exits non-zero so the required check stays missing.
Output carries only HTTP status codes and error types, never URLs, response bodies or tokens.

Env: GH_TOKEN (pm-gate App installation token), GITHUB_REPOSITORY, PR_NUMBER or HEAD_SHA, PM_LOGIN (default amemochan).
"""
import json, os, sys, urllib.error, urllib.request

PM = os.environ.get("PM_LOGIN", "amemochan")
CHECK = "pm-gate"
API = "https://api.github.com"
MAX_PAGES = 30  # 3,000 items per list; more than that is treated as an error, not as "no more items"


class GateError(Exception):
    """Safe to print: never carries URLs, response bodies or tokens."""


def decide(author, head_pusher, pm_approved_head):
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
    """Latest PM review state on the head commit must be APPROVED (a later dismissal/changes request voids it).
    Reviews may span pages and repeat across them: duplicates collapse by id, order is by submission time."""
    unique = {}
    for r in reviews:
        unique[r["id"] if r.get("id") is not None else id(r)] = r
    state = None
    for r in sorted(unique.values(), key=lambda r: (r.get("submitted_at") or "", r.get("id") or 0)):
        if (r.get("user") or {}).get("login") == PM and r.get("commit_id") == head_sha and r.get("state") in (
                "APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            state = r["state"]
    return state == "APPROVED"


def _request(method, url, body=None):
    req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"],
                                          "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r), r.headers.get("Link") or ""
    except urllib.error.HTTPError as e:
        raise GateError(f"GitHub API HTTP {e.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise GateError(f"GitHub API {type(e).__name__}") from None


def _api(method, path, body=None):
    return _request(method, API + path, body)[0]


def next_link(link):
    """rel="next" URL from a Link header; only api.github.com is followed (the token goes with the request)."""
    for part in link.split(","):
        seg = [s.strip() for s in part.split(";")]
        if len(seg) >= 2 and 'rel="next"' in seg[1:]:
            url = seg[0].strip("<>")
            if not url.startswith(API + "/"):
                raise GateError("unexpected pagination host")
            return url
    return None


def paginate(path, stop=None):
    """All items of a list endpoint. stop(page) may end early once the wanted item is seen."""
    url, items = API + path, []
    for _ in range(MAX_PAGES):
        page, link = _request("GET", url)
        if not isinstance(page, list):
            raise GateError("unexpected list response")
        items.extend(page)
        if stop and stop(page):
            return items
        url = next_link(link)
        if not url:
            return items
    raise GateError("too many pages")


def pr_numbers(repo):
    """PR_NUMBER from the event; a workflow_run without one (e.g. fork PR) is resolved from HEAD_SHA."""
    if os.environ.get("PR_NUMBER"):
        return [int(os.environ["PR_NUMBER"])]
    sha = os.environ.get("HEAD_SHA")
    return [p["number"] for p in paginate(f"/repos/{repo}/commits/{sha}/pulls?per_page=100")] if sha else []


def judge(repo, num, pr, head):
    if pr["head"]["repo"] and pr["head"]["repo"]["full_name"] == repo:
        acts = paginate(f"/repos/{repo}/activity?ref={pr['head']['ref']}&per_page=100",
                        stop=lambda page: any(a.get("after") == head for a in page))
        pusher = pusher_of(acts, head)
    else:
        pusher = None  # fork PR: only the approval path applies
    reviews = paginate(f"/repos/{repo}/pulls/{num}/reviews?per_page=100")
    return decide(pr["user"]["login"], pusher, pm_approved(reviews, head))


def evaluate(repo, num):
    pr = _api("GET", f"/repos/{repo}/pulls/{num}")
    head = pr["head"]["sha"]
    try:
        concl, why = judge(repo, num, pr, head)
    except GateError as e:
        concl, why = "failure", f"could not verify approval ({e}); fail-closed, re-run pm-gate"
    except (KeyError, TypeError, AttributeError) as e:
        concl, why = "failure", f"could not verify approval (malformed response: {type(e).__name__}); fail-closed"
    _api("POST", f"/repos/{repo}/check-runs", {"name": CHECK, "head_sha": head, "status": "completed",
                                               "conclusion": concl, "output": {"title": concl, "summary": why}})
    print(f"{CHECK} {head[:7]}: {concl} ({why})")


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    try:
        for num in pr_numbers(repo):
            evaluate(repo, num)
    except (GateError, KeyError, TypeError, ValueError) as e:  # no check posted -> required check stays missing
        detail = str(e) if isinstance(e, GateError) else type(e).__name__
        print(f"{CHECK}: not evaluated ({detail}); the required check stays missing (fail-closed)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

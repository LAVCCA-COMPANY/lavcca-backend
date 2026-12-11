import unittest
import pm_gate as g

H, OLD = "h" * 40, "o" * 40
BOT = "lavcca-agent[bot]"


def rv(user, state, sha=H):
    return {"user": {"login": user}, "state": state, "commit_id": sha}


class Policy(unittest.TestCase):
    def test_pm_own_pr_pm_push_merges_without_review(self):
        self.assertEqual(g.decide("amemochan", "amemochan", False)[0], "success")

    def test_agent_pr_blocked_until_pm_approves(self):
        self.assertEqual(g.decide(BOT, BOT, False)[0], "failure")
        self.assertEqual(g.decide(BOT, BOT, True)[0], "success")

    def test_bot_push_onto_pm_pr_is_blocked(self):
        self.assertEqual(g.decide("amemochan", BOT, False)[0], "failure")

    def test_unknown_pusher_on_pm_pr_fails_closed(self):
        self.assertEqual(g.decide("amemochan", None, False)[0], "failure")

    def test_teammate_pr_needs_pm_approval(self):
        self.assertEqual(g.decide("yangzari", "yangzari", False)[0], "failure")
        self.assertEqual(g.decide("yangzari", "yangzari", True)[0], "success")


class Approval(unittest.TestCase):
    def test_only_pm_approval_on_head_counts(self):
        self.assertTrue(g.pm_approved([rv("amemochan", "APPROVED")], H))
        self.assertFalse(g.pm_approved([rv("amemochan", "APPROVED", OLD)], H))   # stale approval
        self.assertFalse(g.pm_approved([rv(BOT, "APPROVED")], H))                  # bot approval ignored
        self.assertFalse(g.pm_approved([rv("yangzari", "APPROVED")], H))           # teammate approval ignored

    def test_later_dismissal_or_changes_request_voids_approval(self):
        self.assertFalse(g.pm_approved([rv("amemochan", "APPROVED"), rv("amemochan", "DISMISSED")], H))
        self.assertFalse(g.pm_approved([rv("amemochan", "APPROVED"), rv("amemochan", "CHANGES_REQUESTED")], H))
        self.assertTrue(g.pm_approved([rv("amemochan", "APPROVED"), rv("amemochan", "COMMENTED")], H))


class Pusher(unittest.TestCase):
    def test_pusher_of_head_from_activity(self):
        acts = [{"after": H, "activity_type": "push", "actor": {"login": BOT}},
                {"after": OLD, "activity_type": "push", "actor": {"login": "amemochan"}}]
        self.assertEqual(g.pusher_of(acts, H), BOT)
        self.assertEqual(g.pusher_of(acts, OLD), "amemochan")
        self.assertIsNone(g.pusher_of(acts, "x" * 40))
        self.assertEqual(g.pusher_of([{"after": H, "activity_type": "force_push", "actor": {"login": BOT}}], H), BOT)



# --- R1: full pagination, fail-closed, safe output (fake GitHub transport, no network) ---
import contextlib, io, os

REPO, NUM, SECRET = "LAVCCA-COMPANY/lavcca-backend", 7, "TOKEN-UNDER-TEST-do-not-print"


class FakeGitHub:
    """Serves PR, activity and review pages with Link headers; records posted check runs."""

    def __init__(self, reviews, author=BOT, pusher=BOT, page=100, fail_on=None, link_host=g.API):
        self.reviews, self.author, self.pusher, self.page = reviews, author, pusher, page
        self.fail_on, self.link_host, self.posted, self.calls = fail_on, link_host, [], []

    def _pages(self, url, items):
        n = int(url.split("page=")[-1]) if "&page=" in url else 1
        chunk = items[(n - 1) * self.page: n * self.page]
        more = n * self.page < len(items)
        base = url.split("&page=")[0].replace(g.API, self.link_host)
        return chunk, (f'<{base}&page={n + 1}>; rel="next", <{base}&page=99>; rel="last"' if more else "")

    def __call__(self, method, url, body=None):
        self.calls.append((method, url))
        if self.fail_on and self.fail_on in url:
            raise g.GateError("GitHub API HTTP 502")
        if method == "POST":
            self.posted.append(body); return {}, ""
        if url.endswith(f"/pulls/{NUM}"):
            return {"head": {"sha": H, "ref": "agent/x", "repo": {"full_name": REPO}}, "user": {"login": self.author}}, ""
        if "/activity" in url:
            return [{"after": H, "activity_type": "push", "actor": {"login": self.pusher}}], ""
        if "/reviews" in url:
            return self._pages(url, self.reviews)
        raise AssertionError(url)


def review(i, state, sha=H, user="amemochan"):
    return {"id": i, "user": {"login": user}, "state": state, "commit_id": sha, "submitted_at": f"2026-12-11T00:{i // 60:02d}:{i % 60:02d}Z"}


def filler(n, start=1):
    return [review(i, "COMMENTED", user="yangzari") for i in range(start, start + n)]


class Pagination(unittest.TestCase):
    def run_gate(self, fake):
        old, g._request = g._request, fake
        os.environ["GH_TOKEN"] = SECRET
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                g.evaluate(REPO, NUM)
        finally:
            g._request = old
        return fake.posted[-1]["conclusion"], fake.posted[-1]["output"]["summary"], out.getvalue()

    def test_in_place_dismissal_with_over_100_reviews_voids_approval(self):
        reviews = [review(1, "APPROVED")] + filler(150, 2)
        reviews[0] = dict(reviews[0], state="DISMISSED")  # dismissal changes the review in place
        reviews.append(review(300, "COMMENTED"))
        self.assertEqual(self.run_gate(FakeGitHub(reviews))[0], "failure")

    def test_changes_request_on_page_two_voids_page_one_approval(self):
        reviews = [review(1, "APPROVED")] + filler(120, 2) + [review(200, "CHANGES_REQUESTED")]
        fake = FakeGitHub(reviews)
        self.assertEqual(self.run_gate(fake)[0], "failure")
        self.assertEqual(sum(1 for m, u in fake.calls if "/reviews" in u), 2)  # both pages read

    def test_approval_only_on_page_three_is_found(self):
        reviews = filler(230) + [review(400, "APPROVED")]
        self.assertEqual(self.run_gate(FakeGitHub(reviews))[0], "success")

    def test_new_commit_after_approval_needs_new_approval(self):
        reviews = filler(105) + [review(300, "APPROVED", sha=OLD)]
        self.assertEqual(self.run_gate(FakeGitHub(reviews))[0], "failure")

    def test_duplicate_reviews_across_pages_collapse(self):
        r_ok, r_dismissed = review(5, "APPROVED"), review(5, "DISMISSED")
        self.assertFalse(g.pm_approved([r_ok] + filler(3, 10) + [r_dismissed], H))  # same id: last copy wins
        self.assertTrue(g.pm_approved([r_ok, dict(r_ok)], H))

    def test_api_error_mid_pagination_fails_closed_without_leaking(self):
        reviews = [review(1, "APPROVED")] + filler(150, 2)
        concl, summary, out = self.run_gate(FakeGitHub(reviews, fail_on="&page=2"))
        self.assertEqual(concl, "failure")
        for text in (summary, out):
            self.assertNotIn(SECRET, text)
            self.assertNotIn("api.github.com", text)
            self.assertNotIn("Bearer", text)
        self.assertIn("HTTP 502", summary)

    def test_foreign_pagination_host_is_refused(self):
        reviews = [review(1, "APPROVED")] + filler(150, 2)
        fake = FakeGitHub(reviews, link_host="https://evil.example")
        concl, summary, _ = self.run_gate(fake)
        self.assertEqual(concl, "failure")
        self.assertFalse(any("evil.example" in u for _, u in fake.calls))  # token never sent there

    def test_too_many_pages_fails_closed(self):
        concl, summary, _ = self.run_gate(FakeGitHub(filler(g.MAX_PAGES * 2 + 5), page=2))
        self.assertEqual((concl, "too many pages" in summary), ("failure", True))

    def test_pm_normal_merge_path_kept(self):
        self.assertEqual(self.run_gate(FakeGitHub(filler(120), author="amemochan", pusher="amemochan"))[0], "success")

    def test_unposted_result_exits_nonzero(self):
        fake = FakeGitHub([review(1, "APPROVED")])
        old, g._request = g._request, lambda m, u, b=None: (_ for _ in ()).throw(g.GateError("GitHub API HTTP 401"))
        os.environ.update(GH_TOKEN=SECRET, GITHUB_REPOSITORY=REPO, PR_NUMBER=str(NUM))
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                self.assertEqual(g.main(), 1)
        finally:
            g._request = old
        self.assertIn("fail-closed", out.getvalue())
        self.assertNotIn(SECRET, out.getvalue())

    def test_next_link_parsing(self):
        self.assertEqual(g.next_link(f'<{g.API}/x?page=2>; rel="next", <{g.API}/x?page=5>; rel="last"'), f"{g.API}/x?page=2")
        self.assertIsNone(g.next_link(f'<{g.API}/x?page=1>; rel="prev"'))
        self.assertIsNone(g.next_link(""))


if __name__ == "__main__":
    unittest.main()

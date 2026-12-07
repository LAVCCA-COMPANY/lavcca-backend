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


if __name__ == "__main__":
    unittest.main()

import datetime, os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import groom_weekly as g

TODAY = datetime.date(2026, 12, 27)
A = "- [P1] 古い候補を確かめる(壊れる)(alpha-app 2026-12-01)"
B = "- [P2] 弱い候補(alpha-app 2026-09-01)"
C = "- 等級なしの候補(beta-app 2026-12-01)"
REFS = {"x.md": f"# x\n\n## 一\n- [P1] 既存の行\n\n## 二\n- [P0] 別の行\n\n## 候補(レビューで発見)\n{A}\n{B}\n{C}\n"}
NEW = "- [P1] 新しい行を確かめる(壊れる)"


def item(i, action="hold", section="", lines=(), reason=""):
    return {"index": i, "action": action, "section": section, "lines": list(lines), "reason": reason}


def decide(*items, names=("alpha-app",)):
    return g.check_decisions(g.candidates(REFS, TODAY), list(items), REFS, set(names))


def promote(line, section="## 一"):
    return decide(item(0, "promote", section, [line]), item(1), item(2))[0]


class Decisions(unittest.TestCase):
    def test_candidates_read_grade_age_and_repo(self):
        a, b, c = g.candidates(REFS, TODAY)
        self.assertEqual((a["grade"], a["age_days"], a["repos"]), ("P1", 26, ["alpha-app"]))
        self.assertEqual((b["age_days"], c["grade"]), (117, None))
        old = g.candidates({"y.md": "## 候補\n- 【P0】開く(2026-12-22)"}, TODAY)[0]
        self.assertEqual((old["grade"], old["repos"]), ("P0", []))

    def test_missing_or_duplicate_answer_stops_the_run(self):
        for items in ([item(0), item(1)], [item(0), item(1), item(1)], [item(0), item(1), item(3)]):
            with self.assertRaises(g.Stop):
                decide(*items)

    def test_valid_promotion_goes_to_the_end_of_its_section(self):
        ds = decide(item(0, "promote", "## 一", [NEW]), item(1, "discard"), item(2))
        self.assertEqual([d["action"] for d in ds], ["promote", "discard", "hold"])
        self.assertEqual(g.apply(REFS, ds)["x.md"], f"# x\n\n## 一\n- [P1] 既存の行\n{NEW}\n\n## 二\n- [P0] 別の行\n\n## 候補(レビューで発見)\n{C}\n")

    def test_unsafe_promotions_are_held(self):
        for bad in ("- [P2] 等級が下がった行", "- 等級なし", "- [P1] https://example.com を見る", "- [P1] Alpha-App だけで起きる", "- [P1] 出典が残る(2026-12-01)",
                    "- [P1] 既存の行", "- [P1] 見えない\u200b文字", "- [P1] " + "長" * 700, "- [P1] 二行\n- [P1] 目"):
            self.assertEqual(promote(bad)["action"], "hold", bad)
        self.assertEqual(promote(NEW, "## 候補(レビューで発見)")["action"], "hold")
        self.assertEqual(promote("- [P0] 等級が上がった行")["action"], "promote")

    def test_ungraded_or_p2_single_repo_candidates_are_not_promoted(self):
        ds = decide(item(0), item(1, "promote", "## 一", ["- [P2] 新しい"]), item(2, "promote", "## 一", [NEW]))
        self.assertEqual([d["action"] for d in ds], ["hold"] * 3)

    def test_recent_or_undated_candidates_are_not_discarded(self):
        self.assertEqual([d["action"] for d in decide(item(0, "discard"), item(1, "discard"), item(2, "discard"))], ["hold", "discard", "hold"])

    def test_reviewer_rejection_holds_and_missing_verdict_stops(self):
        ds = decide(item(0, "promote", "## 一", [NEW]), item(1), item(2))
        with self.assertRaises(g.Stop):
            g.apply_review(ds, [])
        g.apply_review(ds, [{"index": 0, "ok": False, "problem": "条件が欠けた"}])
        self.assertEqual(g.apply(REFS, ds), REFS)

    def test_oversize_file_is_held(self):
        refs = {"x.md": REFS["x.md"].replace("- [P0] 別の行", "- [P0] " + "x" * (g.SIZE_LIMIT - 420))}
        self.assertLessEqual(len(refs["x.md"].encode()), g.SIZE_LIMIT)
        cands = g.candidates(refs, TODAY)
        ds = g.check_decisions(cands, [item(0, "promote", "## 一", ["- [P1] " + "長" * 190]), item(1), item(2)], refs, set())
        self.assertEqual(ds[0]["action"], "promote")
        g.hold_oversize(refs, ds)
        self.assertEqual(ds[0]["action"], "hold")


def bug(i, *hits):
    return {"id": i, "kind": "bug", "expected": list(hits)}


def clean(i, n):
    return {"id": i, "kind": "clean", "false_positives": n}


class Scores(unittest.TestCase):
    def test_only_lost_hits_and_new_false_positives_are_regressions(self):
        base = {"cases": [bug("a", "hit", "miss"), bug("b", "hit"), bug("c", "miss"), clean("d", 0), clean("e", 1)]}
        new = {"cases": [bug("a", "miss", "hit"), bug("b", "low-severity"), bug("c", "miss"), clean("d", 1), clean("e", 2), bug("新", "miss"), clean("新2", 0)]}
        self.assertEqual(g.regressions(base, new), ["a", "b", "d", "新"])
        self.assertEqual(g.regressions(base, base), [])

    def test_regression_needs_new_to_fail_again_and_old_to_pass(self):
        again = {"cases": [bug("a", "miss"), bug("b", "hit"), clean("d", 1)]}
        control = {"cases": [bug("a", "hit"), bug("b", "hit"), clean("d", 1)]}
        self.assertEqual(g.confirmed(["a", "b", "d"], again, control), ["a"])


if __name__ == "__main__":
    unittest.main()

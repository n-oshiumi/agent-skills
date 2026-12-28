import contextlib, datetime, io, json, os, subprocess, sys, tempfile, unittest
from unittest import mock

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

    def test_source_tag_ignores_story_text_and_bad_dates(self):
        tags = {"web-marketとlp 2026-12-01": (["lp", "web-market"], 26), "hisho 2026-12-01。eval が緑": (["hisho"], 26), "hisho 2026-02-30": (["hisho"], None)}
        for tag, want in tags.items():
            c = g.candidates({"y.md": f"## 候補\n- [P1] 行({tag})"}, TODAY)[0]
            self.assertEqual((c["repos"], c["age_days"]), want)

    def test_old_candidate_without_a_repo_is_not_discarded(self):
        refs = {"y.md": "## 一\n\n## 候補\n- [P1] 行(2026-01-01)"}
        self.assertEqual(g.check_decisions(g.candidates(refs, TODAY), [item(0, "discard")], refs, set())[0]["action"], "hold")

    def test_missing_or_duplicate_answer_stops_the_run(self):
        for items in ([item(0), item(1)], [item(0), item(1), item(1)], [item(0), item(1), item(3)]):
            with self.assertRaises(g.Stop):
                decide(*items)

    def test_valid_promotion_goes_to_the_end_of_its_section(self):
        ds = decide(item(0, "promote", "## 一", [NEW]), item(1, "discard"), item(2))
        self.assertEqual([d["action"] for d in ds], ["promote", "discard", "hold"])
        self.assertEqual(g.apply(REFS, ds)["x.md"], f"# x\n\n## 一\n- [P1] 既存の行\n{NEW}\n\n## 二\n- [P0] 別の行\n\n## 候補(レビューで発見)\n{C}\n")

    def test_unsafe_promotions_are_held(self):
        for bad in ("- [P2] 等級が下がった行", "- 等級なし", "- [P1] https://example.com を見る", "- [P1] Alpha-App だけで起きる", "- [P1] alpha app だけで起きる", "- [P1] 出典が残る(2026-12-01)",
                    "- [P1] 既存の行", "- [P1] 見えない\u200b文字", "- [P1] " + "長" * 700, "- [P1] 二行\n- [P1] 目", "- [P1] 埋め字\u3164がある", "- [P1] 設定に @here があるか",
                    "- [P1] evil.example.com の値か", "- [P1] 送信先はevil.example.comの値か", "- [P1] 生成物の変更なら確認を省く", "- [P1] テストは不要"):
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
    def test_worse_lists_only_what_the_baseline_passed(self):
        base = {"cases": [bug("a", "hit", "miss"), bug("b", "hit"), bug("c", "miss"), clean("d", 0), clean("e", 1)]}
        new = {"cases": [bug("a", "miss", "miss"), bug("b", "low-severity"), bug("c", "miss"), clean("d", 1), clean("e", 2), bug("新", "miss"), clean("新2", 0)]}
        self.assertEqual(g.worse(base, new), {"a": {0}, "b": {0}, "d": {0}, "新": {0}})
        self.assertEqual(g.worse(base, base), {})

    def test_confirmed_compares_the_same_expectation(self):
        again = {"cases": [bug("a", "miss", "miss"), bug("b", "hit"), clean("d", 1)]}
        control = {"cases": [bug("a", "hit", "miss"), bug("b", "hit"), clean("d", 1)]}
        self.assertEqual(g.confirmed({"a": {0}, "b": {0}, "d": {0}}, again, control), ["a"])

    def test_best_keeps_hits_found_on_remeasure(self):
        got = g.best({"cases": [bug("a", "miss", "miss"), clean("d", 1)]}, {"cases": [bug("a", "hit", "miss"), clean("d", 0)]})
        self.assertEqual(got, {"cases": [bug("a", "hit", "miss"), clean("d", 0)]})


GOOD, BAD = [bug("a", "hit"), clean("d", 0)], [bug("a", "miss"), clean("d", 0)]
SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEAK = "SECRET-IN-STDERR"


class WholeRun(unittest.TestCase):
    """本物の git と release.sh を、手元の bare リポに向けて流す。偽物は claude と採点だけ。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.tmp, self.origin, self.root, self.data = tmp.name, tmp.name + "/origin.git", tmp.name + "/clone", tmp.name + "/data"
        env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
               "REVIEW_EVALS_DIR": self.data, "GROOM_CLONE": "1", "GROOM_NOTIFY": f"tee -a {self.tmp}/notice"}
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, **env}
        for p in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(g, "ROOT", self.root), mock.patch.object(g.time, "sleep"), mock.patch.object(sys, "argv", ["groom"])):
            p.start(); self.addCleanup(p.stop)
        seed = tmp.name + "/seed"
        os.makedirs(seed)
        subprocess.run(["cp", "-R", SRC + "/tools", SRC + "/plugins", SRC + "/.claude-plugin", seed + "/"], check=True)
        self.ref = f"{g.REFS}/backend/http.md"
        self.cands = [f"- [P1] 候補{i}を確かめる(壊れる)(alpha-app 2026-12-01)" for i in range(6)]
        with open(f"{seed}/{self.ref}", "w") as f:
            f.write("# http\n\n## 入出力の契約\n- [P1] 既存\n\n## 候補(レビューで発見)\n" + "\n".join(self.cands) + "\n")
        for c in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "seed"]):
            subprocess.run(["git", *c], cwd=seed, check=True)
        subprocess.run(["git", "clone", "-q", "--bare", seed, self.origin], check=True)
        subprocess.run(["git", "clone", "-q", self.origin, self.root], check=True)
        os.makedirs(self.data)
        with open(self.data + "/private-names.txt", "w") as f:
            f.write("alpha-app\n")
        self.first = self.head()
        self.evals = []

    def head(self):
        return subprocess.run(["git", "rev-parse", "main"], cwd=self.origin, capture_output=True, text=True, check=True).stdout.strip()

    def tags(self):
        return subprocess.run(["git", "tag"], cwd=self.origin, capture_output=True, text=True, check=True).stdout.split()

    def notice(self):
        return open(self.tmp + "/notice").read() if os.path.exists(self.tmp + "/notice") else ""

    def ask(self, prompt, schema):
        if schema is g.JUDGE_SCHEMA:
            cands = [json.loads(l) for l in prompt.splitlines() if l.startswith('{"index"')]
            self.assertTrue(cands)
            return [item(c["index"], "promote", "## 入出力の契約", ["- [P1] 昇格した行を確かめる(壊れる)"]) if c["line"] == self.cands[0] else item(c["index"]) for c in cands]
        return [{"index": json.loads(l)["index"], "ok": self.ok, "problem": "条件が欠けた"} for l in prompt.splitlines() if l.startswith('{"index"')]

    def run_groom(self, scores, ok=True, ask=None):
        self.ok, left = ok, dict(scores)
        def evaluate(root, label, only=(), jobs=2):
            self.evals.append(label)
            r = left[label]
            return r() if callable(r) else {"cases": [c for c in r if not only or c["id"] in only]}
        with mock.patch.object(g, "ask", ask or self.ask), mock.patch.object(g, "evaluate", evaluate), contextlib.redirect_stdout(io.StringIO()):
            return g.main()

    def test_ships_and_keeps_the_accepted_scores(self):
        self.assertEqual(self.run_groom({"groom-weekly-baseline": GOOD, "groom-weekly": GOOD}), 0)
        self.assertNotEqual(self.head(), self.first)
        self.assertEqual(len(self.tags()), 1)
        text = subprocess.run(["git", "show", f"main:{self.ref}"], cwd=self.origin, capture_output=True, text=True).stdout
        self.assertIn("- [P1] 昇格した行を確かめる(壊れる)\n\n## 候補", text)
        self.assertNotIn(self.cands[0], text)
        self.assertEqual(json.load(open(self.data + "/groom-baseline.json"))["cases"], GOOD)
        self.assertIn("出しました", self.notice())
        self.assertNotIn("昇格した行", self.notice())

    def test_worse_scores_never_ship_even_the_week_after(self):
        scores = {"groom-weekly-baseline": GOOD, "groom-weekly": BAD, "groom-weekly-again": BAD, "groom-weekly-control": GOOD}
        for _ in range(2):
            self.assertEqual(self.run_groom(scores), 1)
            self.assertEqual((self.head(), self.tags()), (self.first, []))
        self.assertEqual(self.evals.count("groom-weekly-baseline"), 1)
        self.assertEqual(self.evals.count("groom-weekly-again"), 2)
        self.assertIn("検出か誤検知が悪くなった", self.notice())
        self.assertIn("採点が悪くなった", json.load(open(self.data + "/groom-rejected.json"))[g.key(self.cands[0])])

    def push_from_elsewhere(self, edit):
        subprocess.run(["git", "clone", "-q", self.origin, self.tmp + "/other"], check=True)
        path = f"{self.tmp}/other/{self.ref}"
        text = open(path).read()
        with open(path, "w") as f:
            f.write(edit(text))
        subprocess.run("git commit -qam x && git push -q origin main", shell=True, cwd=self.tmp + "/other", check=True)

    def test_recovers_after_a_stopped_week_when_main_changed_the_same_file(self):
        self.assertEqual(self.run_groom({"groom-weekly-baseline": GOOD, "groom-weekly": BAD, "groom-weekly-again": BAD, "groom-weekly-control": GOOD}), 1)
        self.push_from_elsewhere(lambda t: t + "- [P1] 足した候補(alpha-app 2026-12-02)\n")
        self.evals = []
        self.assertEqual(self.run_groom({"groom-weekly": GOOD}), 0)
        self.assertEqual(self.evals, ["groom-weekly"])

    def test_a_release_by_hand_remeasures_the_baseline(self):
        with open(self.data + "/groom-baseline.json", "w") as f:
            json.dump({"rev": g.content_rev(self.root), "cases": BAD}, f)
        self.push_from_elsewhere(lambda t: t.replace("- [P1] 既存", "- [P1] 人が直した行"))
        self.assertEqual(self.run_groom({"groom-weekly-baseline": GOOD, "groom-weekly": BAD, "groom-weekly-again": BAD, "groom-weekly-control": GOOD}), 1)
        self.assertEqual((self.evals[0], self.tags()), ("groom-weekly-baseline", []))

    def test_real_scoring_and_release_are_wired_together(self):
        repo = self.tmp + "/repos/x/y"
        subprocess.run(f"mkdir -p {repo} {self.data}/cases {self.tmp}/bin && cd {repo} && git init -q -b main && echo a > f && git add f && git commit -qm a && echo b > f && git commit -qam b", shell=True, check=True)
        base, head = subprocess.run(["git", "rev-parse", "HEAD~1", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.split()
        case = {"repo": "x/y", "base": base, "head": head, "intent": "x"}
        for c in ({"id": "a", "kind": "bug", "split": "dev", "expected": [{"file": "f", "lines": [1, 1], "bug": "x"}], **case}, {"id": "d", "kind": "clean", "split": "holdout", **case}):
            with open(f"{self.data}/cases/{c['id']}.json", "w") as f:
                json.dump(c, f)
        # bug の採点だけ、最初の1回は壊れた答えを返す
        with open(self.tmp + "/bin/claude", "w") as f:
            f.write(f"""#!/bin/sh
case "$PWD" in
  *review-eval-a-*) if [ -e {self.tmp}/once ]; then echo '{{"structured_output":{{"findings":[{{"severity":"P1","file":"f","line":1,"summary":"x"}}]}}}}'; else touch {self.tmp}/once; echo broken; fi ;;
  *) echo '{{"structured_output":{{"findings":[]}}}}' ;;
esac
""")
        os.chmod(self.tmp + "/bin/claude", 0o755)
        self.ok = True
        env = {"PATH": self.tmp + "/bin:" + os.environ["PATH"], "REVIEW_EVALS_REPOS": self.tmp + "/repos"}
        with mock.patch.dict(os.environ, env), mock.patch.object(g, "ask", self.ask), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(g.main(), 0)
        self.assertEqual(len(self.tags()), 1)
        self.assertEqual(json.load(open(self.data + "/groom-baseline.json"))["cases"], GOOD)

    def test_failed_cases_are_retried_once(self):
        os.makedirs(self.data + "/cases")
        for i in ("a", "d"):
            with open(f"{self.data}/cases/{i}.json", "w") as f:
                json.dump({"id": i, "repo": "x/y"}, f)
        runs = [[GOOD[0]], [GOOD[1]]]
        with mock.patch.object(g, "run_eval", lambda root, label, only, jobs: runs.pop(0)), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(g.evaluate(self.root, "x")["cases"], GOOD)
            runs[:] = [[GOOD[0]], []]
            with self.assertRaises(g.Stop):
                g.evaluate(self.root, "x")

    def test_noise_ships_and_the_next_baseline_keeps_the_hit(self):
        self.assertEqual(self.run_groom({"groom-weekly-baseline": GOOD, "groom-weekly": BAD, "groom-weekly-again": GOOD, "groom-weekly-control": GOOD}), 0)
        self.assertEqual(json.load(open(self.data + "/groom-baseline.json"))["cases"], GOOD)
        self.assertIn("測り直し", self.notice())

    def test_notice_tells_what_the_retest_showed(self):
        def run(first, second, false_positives):
            return [{"id": "a", "kind": "bug", "expected": [first, second]}, {"id": "d", "kind": "clean", "false_positives": false_positives}, *({"id": i, "kind": "clean", "false_positives": 0} for i in "ef")]
        good, bad = run("hit", "hit", 0), run("miss", "hit", 1)
        # 1回目と別の期待だけが落ちた回(3つ目)は、悪化の判定と同じく数えない
        for again, control, want in ((good, bad, "新しい版 0件・前の版 2件"), (bad, bad, "新しい版 2件・前の版 2件"), (run("hit", "miss", 0), run("hit", "miss", 1), "新しい版 0件・前の版 1件")):
            runs = {"groom-weekly-baseline": good, "groom-weekly": bad, "groom-weekly-again": again, "groom-weekly-control": control}
            with mock.patch.object(g, "load", lambda name, default: default), mock.patch.object(g, "save"), \
                    mock.patch.object(g, "evaluate", lambda root, label, only=(), jobs=2: {"cases": [c for c in runs[label] if not only or c["id"] in only]}), \
                    contextlib.redirect_stdout(io.StringIO()):
                summary, _ = g.assert_not_worse(self.first)
            text = g.message("1.0.1", [], summary)
            self.assertIn("下回った 2件", text)
            self.assertIn(want, text)
        self.assertNotIn("測り直し", g.message("1.0.1", [], g.tally(GOOD)))

    def test_main_moving_during_evaluation_stops(self):
        def moved():
            subprocess.run("git clone -q origin.git other && cd other && git commit -q --allow-empty -m x && git push -q origin main", shell=True, cwd=self.tmp, check=True)
            return {"cases": GOOD}
        self.assertEqual(self.run_groom({"groom-weekly-baseline": GOOD, "groom-weekly": moved}), 1)
        self.assertEqual(self.tags(), [])
        self.assertIn("main が進んだ", self.notice())

    def test_rejected_push_leaves_no_tag_and_the_next_week_ships(self):
        hook = self.origin + "/hooks/pre-receive"
        with open(hook, "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(hook, 0o755)
        scores = {"groom-weekly-baseline": GOOD, "groom-weekly": GOOD}
        self.assertEqual(self.run_groom(scores), 1)
        self.assertEqual((self.head(), self.tags()), (self.first, []))
        self.assertIn("配信に失敗した", self.notice())
        os.remove(hook)
        self.assertEqual(self.run_groom(scores), 0)
        self.assertEqual(len(self.tags()), 1)

    def test_unverifiable_push_is_not_reported_as_unshipped(self):
        with mock.patch.object(g, "remote_main", lambda: None):
            self.assertEqual(self.run_groom({"groom-weekly-baseline": GOOD, "groom-weekly": GOOD}), 1)
        self.assertIn("確かめられませんでした", self.notice())
        self.assertNotIn("今の版はそのまま", self.notice())

    def test_reviewer_rejection_costs_no_evaluation_and_is_remembered(self):
        self.assertEqual(self.run_groom({}, ok=False), 0)
        self.assertEqual((self.evals, self.head(), self.notice()), ([], self.first, ""))
        seen = []
        def ask(prompt, schema):
            seen.append(prompt)
            return self.ask(prompt, schema)
        self.run_groom({}, ok=False, ask=ask)
        self.assertIn("条件が欠けた", seen[0])

    def test_dry_run_changes_nothing(self):
        with mock.patch.object(sys, "argv", ["groom", "--dry-run"]):
            self.assertEqual(self.run_groom({}), 0)
        self.assertEqual((self.evals, self.head(), self.notice(), os.listdir(self.data)), ([], self.first, "", ["private-names.txt"]))
        self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=self.root, capture_output=True, text=True).stdout, "")

    def test_errors_do_not_leak_details_into_the_notice(self):
        def ask(prompt, schema):
            raise ValueError(LEAK)
        self.assertEqual(self.run_groom({}, ask=ask), 1)
        self.assertIn("ValueError", self.notice())
        self.assertNotIn(LEAK, self.notice())

    def test_empty_private_names_stops(self):
        open(self.data + "/private-names.txt", "w").close()
        self.assertEqual(self.run_groom({}), 1)
        self.assertEqual(self.head(), self.first)

    def test_missing_private_names_stops(self):
        os.remove(self.data + "/private-names.txt")
        self.assertEqual(self.run_groom({}), 1)
        self.assertEqual(self.head(), self.first)


if __name__ == "__main__":
    unittest.main()

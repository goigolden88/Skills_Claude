"""Тесты merge_ready.py: python3 scripts/test_merge_ready.py"""
import copy
import os
import unittest
from unittest import mock

import merge_ready as m

SHA = "a" * 40
TEXT = f"**Можно сливать**\n\nСделано.\n\n**Проверить человеку:**\n* критическая: Открыть план\n\n<!-- ревьюер: {SHA} -->"
PULL = {"number": 5, "title": "Планы", "body": "Closes #4", "draft": False, "mergeable_state": "clean",
        "user": {"login": m.BOT}, "labels": [{"name": "можно-сливать"}],
        "head": {"sha": SHA, "repo": {"full_name": "o/Avto"}}, "base": {"repo": {"full_name": "o/Avto"}}}
RUNS = [{"status": "completed", "conclusion": "success"}, {"status": "completed", "conclusion": "skipped"}]


def said(text, who=m.ACTIONS):
    return [{"user": {"login": who}, "body": text}]


def why(text=TEXT, runs=RUNS, task="- **Миграция.** Нет.", who=m.ACTIONS, **pull):
    return m.reasons({**copy.deepcopy(PULL), **pull}, said(text, who), runs, task)


class Ready(unittest.TestCase):
    def test_ready(self):
        self.assertEqual(why(), [])

    def test_held(self):
        run = {"status": "completed", "conclusion": "failure"}
        for name, no in {
            "чужой вердикт": why(who="someone"), "без вердикта": why(""),
            "новый коммит": why(TEXT.replace(SHA, "b" * 40)),
            "против": why(TEXT.replace("**Можно сливать**", "**Не сливать**")), "без метки": why(labels=[]),
            "ослаблены": why(TEXT + "\n**Прежние проверки ослаблены:** прогон"),
            "отметка": why(TEXT + "\n**Скрипт отметил:** PR трогает workflow и настройки GitHub (`.github/`) — сливать, только если"),
            "файлы не прочитались": why(TEXT + "\n**Скрипт отметил:** список файлов PR не прочитался — посмотреть."),
            "миграция": why(task="**Миграция:** версия 7"), "без задачи": why(task=None),
            "красные": why(runs=[*RUNS, run]), "нет проверок": why(runs=[]),
            "идут": why(runs=[*RUNS, {"status": "in_progress", "conclusion": None}]),
            "конфликт": why(mergeable_state="dirty"), "черновик": why(draft=True),
            "сессия": why(user={"login": "goigolden88"}),
            "форк": why(head={"sha": SHA, "repo": {"full_name": "x/Avto"}}), "форк удалён": why(head={"sha": SHA, "repo": None}),
        }.items():
            self.assertTrue(no, name)

    def test_critical_named(self):
        self.assertEqual(m.critical(TEXT), ["Открыть план"])

    def run_repo(self, merge, files):
        calls, lines = [], []

        def api(path, *args, token=None):
            if path.endswith("/merge"):
                calls.append((path, args, token))
                return {}
            if "/issues/4" in path:
                return {"body": "Миграция: нет"}
            return {**copy.deepcopy(PULL), "number": int(path.rsplit("/", 1)[1])}

        def pages(path):
            if "state=open" in path:
                return [{"number": 7}, {"number": 5}]
            if path.endswith("/comments"):
                return said(TEXT)
            if path.endswith("/check-runs"):
                return RUNS
            return [{"filename": name} for name in files[int(path.split("/")[4])]]

        with mock.patch.object(m, "api", api), mock.patch.object(m, "pages", pages), \
                mock.patch.dict(os.environ, {"MERGE_TOKEN": "key"}):
            ready = m.one_repo("o/Avto", merge, lines.append)
        return ready, calls, "\n".join(lines)

    def test_list_never_merges(self):
        ready, calls, text = self.run_repo(False, {5: ["a"], 7: ["b"]})
        self.assertEqual((ready, calls), (2, []))
        self.assertIn("проверить: Открыть план", text)

    def test_merge_exact_commit_old_first(self):
        ready, calls, _ = self.run_repo(True, {5: ["a"], 7: ["b"]})
        self.assertEqual([c[0] for c in calls], ["repos/o/Avto/pulls/5/merge", "repos/o/Avto/pulls/7/merge"])
        self.assertIn(f"sha={SHA}", calls[0][1])
        self.assertEqual((ready, calls[0][2]), (2, "key"))

    def test_same_file_waits(self):
        ready, calls, text = self.run_repo(True, {5: ["a", "x"], 7: ["b", "x"]})
        self.assertEqual((ready, len(calls)), (1, 1))
        self.assertIn("те же файлы", text)

    def test_no_key(self):
        with mock.patch.dict(os.environ, {"MERGE_TOKEN": "", "GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(m.main(["merge"]), 1)

    def run_main(self, env):
        seen, lines = [], []

        def one(repo, merge, say, named=None):
            seen.append((repo, m.READ["token"]))
            return 0

        rules = {"repos": {"Avto": {}, "FamilyCore": {"closed": "ядро"}},
                 "button": {"Otdel_Ubytiya": {}, "Kot": {"private": True}}}
        with mock.patch.object(m, "one_repo", one), mock.patch.object(m.classes, "load_rules", lambda: rules), \
                mock.patch.dict(os.environ, {"OWNER": "o", **env}, clear=True), \
                mock.patch("builtins.print", lambda line, **_: lines.append(line)):
            code = m.main(["list"])
        return code, seen, "\n".join(lines)

    def test_private_read_by_key_only(self):
        code, seen, _ = self.run_main({"MERGE_TOKEN": "key"})
        self.assertEqual((code, seen), (0, [("o/Avto", None), ("o/Otdel_Ubytiya", None), ("o/Kot", "key")]))
        self.assertIsNone(m.READ["token"])

    def test_private_named_without_key(self):
        code, seen, text = self.run_main({})
        self.assertEqual((code, [repo for repo, _ in seen]), (0, ["o/Avto", "o/Otdel_Ubytiya"]))
        self.assertIn("не прочитал Kot", text)

    def test_private_checks_last_run(self):
        runs = [{"workflow_id": 1, "created_at": "2", "status": "completed", "conclusion": "success"},
                {"workflow_id": 1, "created_at": "1", "status": "completed", "conclusion": "failure"},
                {"workflow_id": 2, "created_at": "1", "status": "completed", "conclusion": "failure"}]
        with mock.patch.dict(m.READ, {"token": "key"}), mock.patch.object(m, "pages", lambda path: runs):
            self.assertEqual([r["conclusion"] for r in m.checks("o/Kot", SHA)], ["success", "failure"])

    def named(self, title="Слить: Avto#5@aaaaaaa", app=None, pull=None, runs=RUNS, owner="o", issue=None):
        """Заявка целиком, до слияния: (код, слитые адреса, что сказано)."""
        calls, lines = [], []

        def api(path, *args, token=None):
            if path.endswith("/merge"):
                calls.append(path)
                return {}
            if path == "ISSUE":
                return issue or {"user": {"login": owner}, "performed_via_github_app": app}
            if "/issues/4" in path:
                return {"body": "Миграция: нет"}
            base = {**copy.deepcopy(PULL), "state": "open", "merged_at": None}
            base["base"]["ref"] = "main"
            return {**base, **(pull or {})}

        def pages(path):
            return said(TEXT) if path.endswith("/comments") else runs if path.endswith("/check-runs") else [{"filename": "a"}]

        env = {"MERGE_TOKEN": "key", "OWNER": "o", "ISSUE": "ISSUE", "TITLE": title}
        with mock.patch.object(m, "api", api), mock.patch.object(m, "pages", pages), \
                mock.patch.dict(os.environ, env, clear=True), mock.patch("builtins.print", lambda line, **_: lines.append(line)):
            code = m.main(["named"])
        return code, calls, "\n".join(lines)

    def test_named_merges_only_named(self):
        self.assertEqual(self.named()[:2], (0, ["repos/o/Avto/pulls/5/merge"]))

    def test_named_session_pull(self):
        mine = {"user": {"login": "o"}, "labels": []}
        self.assertEqual(self.named(pull=mine)[1], ["repos/o/Avto/pulls/5/merge"])
        red = [{"status": "completed", "conclusion": "failure"}, *RUNS]
        for name, got in {
            "красные": self.named(pull=mine, runs=red), "нет проверок": self.named(pull=mine, runs=[]),
            "конфликт": self.named(pull={**mine, "mergeable_state": "dirty"}), "черновик": self.named(pull={**mine, "draft": True}),
            "чужой": self.named(pull={"user": {"login": "x"}}),
            "не в main": self.named(pull={**mine, "base": {"ref": "dev", "repo": {"full_name": "o/Avto"}}}),
        }.items():
            self.assertEqual(got[1], [], name)
            self.assertIn("не беру", got[2], name)

    def test_named_holds(self):
        for name, got in {
            "создала сессия": self.named(app={"slug": "claude"}), "создал другой": self.named(owner="x"),
            "GitHub не сказал кем": self.named(issue={"user": {"login": "o"}}),
            "новый коммит": self.named("Слить: Avto#5@bbbbbbb"), "без коммита": self.named("Слить: Avto#5"),
            "закрытый репо": self.named("Слить: FamilyCore#5@aaaaaaa"), "незнакомый": self.named("Слить: Chuzhoy#5@aaaaaaa"),
            "ревьюер против": self.named(pull={"labels": []}), "уже слит": self.named(pull={"state": "closed", "merged_at": "2026"}),
        }.items():
            self.assertEqual(got[1], [], name)


if __name__ == "__main__":
    unittest.main()

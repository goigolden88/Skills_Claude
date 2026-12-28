"""Тесты classes.py: python3 scripts/test_classes.py"""
import unittest

import classes as c

RULES = c.load_rules()


def pr(*names, repo="Avto", minus=0, lines=10, body="", labels=(), result=None, status="modified"):
    return {"repo": repo, "body": body, "labels": list(labels), "result": result,
            "files": [{"filename": n, "status": status, "additions": lines, "deletions": minus} for n in names]}


OK = {"verdict": "можно-сливать", "findings": [], "checks": [], "weakened": {"answer": "нет", "where": ""}}


class Classes(unittest.TestCase):
    def kind(self, name, repo="Avto", minus=0, **kw):
        return c.classify({"filename": name, "status": "modified", "additions": 1, "deletions": minus, **kw}, RULES, repo)[0]

    def test_text_is_a(self):
        for name in ("src/screens/Help.tsx", "src/changes.ts", "src/styles.css", "docs/05-Решения.md"):
            self.assertEqual(self.kind(name, minus=3), "А", name)

    def test_checks_only_grow(self):
        self.assertEqual(self.kind("src/screens/help.test.ts"), "А")
        self.assertEqual(self.kind("scripts/smoke.mjs", minus=1), "В")
        self.assertEqual(self.kind("src/a.test.ts", status="removed"), "В")

    def test_never(self):
        for name in ("src/shared", "zvonok", ".github/workflows/ci.yml", "CLAUDE.md", "docs/правила-ревью.md",
                     "package.json", "src/app/model.ts", "src/notify.ts", "server/src/http.ts", "src/screens/db.ts",
                     "src/modules/log/import.ts", "src/modules/food/useFood.ts", "src/неведомо.ts"):
            self.assertEqual(self.kind(name, repo="Trapeza"), "В", name)

    def test_rename_out_of_never(self):
        self.assertEqual(self.kind("src/screens/Help.tsx", previous_filename="src/app/model.ts"), "В")

    def test_money_wins_over_screen(self):
        self.assertEqual(self.kind("src/screens/Month.tsx", repo="Zloty"), "В")
        self.assertEqual(self.kind("src/screens/Plans.tsx"), "Б")

    def test_model_cannot_lower_weight(self):
        low = {**OK, "checks": [{"weight": "мелкая", "text": "Открыть копию"}]}
        self.assertEqual(c.checks(pr("src/app/model.ts", result=low), RULES)[0], ("критическая", "Открыть копию"))

    def test_floor_lifts_only_one(self):
        many = {**OK, "checks": [{"weight": "мелкая", "text": "Вид"}, {"weight": "важная", "text": "Обмен"}]}
        self.assertEqual(c.checks(pr("src/app/model.ts", result=many), RULES),
                         [("критическая", "Обмен"), ("мелкая", "Вид")])

    def test_silence_is_not_lowering(self):
        self.assertEqual(c.checks(pr("src/app/model.ts", result=OK), RULES)[0][0], "критическая")
        self.assertEqual(c.checks(pr("src/styles.css", result=OK), RULES), [])

    def test_shadow(self):
        self.assertEqual(c.shadow(pr("src/styles.css", result=OK), RULES), ("А", []))
        self.assertEqual(c.shadow(pr("src/screens/Plans.tsx", result=OK), RULES)[0], "Б")
        for no in (pr("src/styles.css", lines=1501, result=OK), pr("src/styles.css", repo="FamilyCore", result=OK),
                   pr("src/styles.css", repo="Новый", result=OK), pr("src/styles.css", repo="Torg_Sin", result=OK),
                   pr("src/styles.css", result={**OK, "verdict": "не-сливать"}),
                   pr("src/styles.css", result={**OK, "checks": [{"weight": "критическая", "text": "x"}]}),
                   pr("src/styles.css", repo="Zloty", result=OK), pr("src/app/model.ts", result=OK),
                   pr("scripts/smoke.mjs", minus=1, result={**OK, "weakened": {"answer": "да", "where": "x"}}),
                   pr("scripts/smoke.mjs", minus=1, result={"verdict": "можно-сливать", "findings": [], "checks": []}),
                   pr("scripts/smoke.mjs", minus=1, result=None),
                   pr("src/styles.css", body="- **Миграция.** Версия 7, поле добавляется.", result=OK)):
            would, why = c.shadow(no, RULES)
            self.assertEqual(would, "", no)
            self.assertTrue(why)
        self.assertEqual(c.shadow(pr("src/styles.css", body="- **Миграция.** Нет.", result=OK), RULES)[0], "А")

    def test_shadow_softer(self):
        """Ш-281: размер до 1500, счёт на экране и прежние проверки с ответом «не ослаблены» не держат."""
        many = pr(*[f"src/screens/P{i}.tsx" for i in range(20)], lines=70, result=OK)
        for yes in (many, pr("scripts/smoke.mjs", minus=1, result=OK), pr("src/modules/log/rows.ts", result=OK)):
            self.assertEqual(c.shadow(yes, RULES), ("Б", []), yes)

    def test_migration_forms(self):
        for yes in ("**Миграция:** версия 7", "- **Миграция данных.** поле", "Миграция: новое хранилище", "**Миграция**: версия 3"):
            self.assertTrue(c.migration("текст\n" + yes), yes)
        for no in ("- **Миграция.** Нет.", "**Миграция:** не нужна", "Миграция: нет", "", None, "слово миграция в тексте"):
            self.assertFalse(c.migration(no), no)

    def test_writes_in_patch(self):
        for writes, kind in ((True, "В"), (None, "В"), (False, "Б")):
            self.assertEqual(self.kind("src/screens/Plans.tsx", writes=writes), kind, writes)
        self.assertEqual(self.kind("src/styles.css", writes=None), "А")

    def test_data_screens(self):
        for name in ("src/screens/Backup.tsx", "src/screens/Settings.tsx", "src/screens/Import.tsx", "src/sync/ports.ts"):
            self.assertEqual(c.classify({"filename": name}, RULES, "Avto")[2], "критическая", name)

    def test_unknown_is_important(self):
        self.assertEqual(c.checks(pr("src/неведомо.ts", result=OK), RULES)[0][0], "важная")


if __name__ == "__main__":
    unittest.main()

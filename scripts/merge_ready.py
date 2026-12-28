#!/usr/bin/env python3
"""Кнопка «слить готовые» (Ш-281, Ш-285, Ш-286 Штаба): нажимает человек, сливает скрипт. Без Claude.

  merge_ready.py list   — что слилось бы и что нет, с причиной
  merge_ready.py merge  — слить; ключ — MERGE_TOKEN (служебный ключ запуска не разбудил бы выкладку)

Берёт PR бота, у которого вердикт «можно сливать» стоит на последнем коммите, проверки зелёные и
слияние чистое. Держит то, что возвратом PR не отменить, и правку самого конвейера: миграцию данных,
`.github`, инструкции агентов, зависимости, ослабленные проверки. Критическую проверку человеку не
держит — называет: она стоит почти в каждом вердикте. Репо — из auto/rules.json: `repos` без `closed`
и `button` — игры, для которых нет правил «Тени». `private` — репо не видно служебному ключу запуска,
читает его MERGE_TOKEN (Issues и Actions — Read).

`named` — одно касание (Ш-287): человек открыл готовую ссылку и создал задачу «Слить: Avto#5@1a2b3c4»;
сливаются только названные PR ровно на названном коммите, PR сессии — тоже.
Вход (env): GH_TOKEN, OWNER, STOP_REPO; REPOS — через пробел, вместо всех.
"""
import json
import os
import re
import subprocess
import sys
import time

import classes

BOT = "claude[bot]"
ACTIONS = "github-actions[bot]"
GREEN = {"success", "skipped", "neutral"}
READ = {"token": None}  # чем читать репо; None — служебный ключ запуска


def api(path, *args, token=None):
    token = token or READ["token"]
    env = {**os.environ, "GH_TOKEN": token} if token else None
    done = subprocess.run(["gh", "api", path, *args], capture_output=True, text=True, env=env)
    if done.returncode:
        raise RuntimeError((done.stderr or done.stdout).strip().splitlines()[-1][:200])
    return json.loads(done.stdout) if done.stdout.strip() else None


def pages(path):
    out, n = [], 1
    while True:
        part = api(f"{path}{'&' if '?' in path else '?'}per_page=100&page={n}")
        part = (part.get("check_runs") or part.get("workflow_runs") or []) if isinstance(part, dict) else part
        out += part
        if len(part) < 100:
            return out
        n += 1


def checks(repo, sha):
    """Проверки коммита. Своему ключу GitHub не отдаёт check-runs — в закрытом репо берём прогоны
    Actions, последний у каждого workflow."""
    if not READ["token"]:
        return pages(f"repos/{repo}/commits/{sha}/check-runs")
    last = {}
    for run in sorted(pages(f"repos/{repo}/actions/runs?head_sha={sha}"), key=lambda run: run["created_at"]):
        last[run["workflow_id"]] = run
    return list(last.values())


def verdict(comments):
    """Последний вердикт скрипта ревьюера: (коммит, текст); нет — (None, "")."""
    for each in reversed(comments):
        found = re.search(r"<!-- ревьюер: ([0-9a-f]{40}) -->", each["body"])
        if each["user"]["login"] == ACTIONS and found:
            return found[1], each["body"]
    return None, ""


def state_reasons(pull, runs):
    """Проверки и состояние PR: общее для PR исполнителя и сессии."""
    no = []
    if not any(run["conclusion"] == "success" for run in runs):
        no.append("проверки не проходили")
    elif any(run["status"] != "completed" for run in runs):
        no.append("проверки ещё идут")
    elif any(run["conclusion"] not in GREEN for run in runs):
        no.append("проверки красные")
    state = pull.get("mergeable_state")
    if state != "clean":
        no.append({"dirty": "конфликт с main", "behind": "отстал от main"}.get(state, "GitHub не даёт слить"))
    return no


def session_reasons(pull, runs):
    """PR сессии: ревьюера у него нет, поэтому берётся только названный человеком (Ш-287 Штаба)."""
    if (pull["head"]["repo"] or {}).get("full_name") != pull["base"]["repo"]["full_name"]:
        return ["ветка из чужой копии репо"]
    if pull["user"]["login"] != os.environ["OWNER"]:
        return ["PR чужого человека"]
    if pull["draft"]:
        return ["черновик"]
    if pull["base"]["ref"] != "main":
        return ["PR не в main"]
    return state_reasons(pull, runs)


def reasons(pull, comments, runs, task):
    """Почему не сливать; пусто — можно. Чего не знаем, то держит."""
    if (pull["head"]["repo"] or {}).get("full_name") != pull["base"]["repo"]["full_name"]:
        return ["ветка из чужой копии репо"]
    if pull["user"]["login"] != BOT:
        return ["PR сессии, а не исполнителя"]
    if pull["draft"]:
        return ["черновик"]
    no = []
    sha, text = verdict(comments)
    if not sha:
        no.append("вердикта ещё нет")
    elif sha != pull["head"]["sha"]:
        no.append("вердикт на прошлый коммит")
    elif not text.startswith("**Можно сливать**") or "можно-сливать" not in [l["name"] for l in pull["labels"]]:
        no.append("ревьюер против")
    if "**Прежние проверки ослаблены:**" in text:
        no.append("прежние проверки ослаблены")
    marked = re.search(r"\*\*Скрипт отметил:\*\* (?:PR трогает )?(.+?)(?: — |$)", text, re.M)
    if marked:
        no.append(marked[1])
    if task is None:
        no.append("не нашёл задачу — не знаю, есть ли миграция данных")
    elif classes.migration(task):
        no.append("миграция данных: обратно не отменить")
    return no + state_reasons(pull, runs)


def critical(text):
    return re.findall(r"^\* критическая: (.+)$", text, re.M)


def fresh(repo, number):
    """PR с посчитанным слиянием: GitHub считает его не сразу."""
    for _ in range(8):
        pull = api(f"repos/{repo}/pulls/{number}")
        if pull.get("mergeable_state") != "unknown":
            break
        time.sleep(float(os.environ.get("PAUSE", 4)))
    return pull


def task_of(repo, pull):
    found = re.search(r"(?:closes|fixes|resolves)\s+#(\d+)", pull["body"] or "", re.I)
    return (api(f"repos/{repo}/issues/{found[1]}")["body"] or "") if found else None


def one_repo(repo, merge, say, named=None):
    """Все открытые PR исполнителя; `named` — {номер: начало коммита}: только они, и PR сессии тоже."""
    taken = set()
    ready = 0
    for number in sorted(named or (each["number"] for each in pages(f"repos/{repo}/pulls?state=open"))):
        link = f"[{repo.split('/')[1]}#{number}](https://github.com/{repo}/pull/{number})"
        try:
            pull = fresh(repo, number)
            sha = pull["head"]["sha"]
            if named and pull["state"] != "open":
                say(f"- уже {'слит' if pull['merged_at'] else 'закрыт'}: {link} {pull['title']}")
                continue
            comments = pages(f"repos/{repo}/issues/{number}/comments")
            if named and not sha.startswith(named[number]):
                no = ["после ссылки в PR появился новый коммит — нужна новая ссылка"]
            elif named and pull["user"]["login"] != BOT:
                no = session_reasons(pull, checks(repo, sha))
            else:
                no = reasons(pull, comments, checks(repo, sha), task_of(repo, pull))
            files = {name for f in pages(f"repos/{repo}/pulls/{number}/files")
                     for name in (f["filename"], f.get("previous_filename")) if name}
            if not no and files & taken:
                no = ["правит те же файлы, что слитый перед ним, — нажать ещё раз после новой проверки"]
            title = f"{link} {pull['title']}"
            if no:
                say(f"- не беру: {title} — {'; '.join(no)}")
                continue
            if merge:
                # sha — сливается ровно проверенный коммит: появился новый — GitHub откажет.
                api(f"repos/{repo}/pulls/{number}/merge", "-X", "PUT", "-f", f"sha={sha}",
                    "-f", "merge_method=merge", token=os.environ["MERGE_TOKEN"])
            taken |= files
            ready += 1
            say(f"- **{'слит' if merge else 'готов'}:** {title}")
            for text in critical(verdict(comments)[1]):
                say(f"  - проверить: {text}")
        except (RuntimeError, KeyError, TypeError) as error:
            say(f"- не вышло: {link} — {error}")
    return ready


def asked(title):
    """Заявка «Слить: Avto#5@1a2b3c4, …» → {репо: {номер: начало коммита}}."""
    out = {}
    for repo, number, sha in re.findall(r"([A-Za-z_]+)#(\d+)@([0-9a-f]{7,40})\b", title):
        out.setdefault(repo, {})[int(number)] = sha
    return out


def by_human(issue):
    """Заявку создал сам хозяин на GitHub. Созданное сессией подписано приложением — его не берём."""
    return issue["user"]["login"] == os.environ["OWNER"] and issue.get("performed_via_github_app", "нет поля") is None


def stopped():
    where = os.environ.get("STOP_REPO")
    return where and api(f"repos/{where}/issues?state=open&labels=%D1%81%D1%82%D0%BE%D0%BF-%D0%B2%D1%81%D1%91&per_page=1")


def main(argv):
    if argv not in (["list"], ["merge"], ["named"]):
        print(__doc__, file=sys.stderr)
        return 2
    merge = argv != ["list"]
    path = os.environ.get("REPORT") or os.environ.get("GITHUB_STEP_SUMMARY")

    def say(line):
        print(line, flush=True)
        if path:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    if merge and not os.environ.get("MERGE_TOKEN"):
        say("Нет ключа `MERGE_TOKEN` — слить нечем. Список показывает и без него.")
        return 1
    if merge and stopped():
        say("Открыта задача «стоп-всё» — ничего не сливаю.")
        return 1
    rules = classes.load_rules()
    button = rules.get("button", {})
    known = [*(name for name, own in rules["repos"].items() if not own.get("closed")), *button]
    repos, named = os.environ.get("REPOS", "").split() or known, {}
    if argv == ["named"]:
        if not by_human(api(os.environ["ISSUE"])):
            say("Заявку создал не человек — ничего не сливаю.")
            return 1
        named = asked(os.environ["TITLE"])
        repos = [name for name in named if name in known]
        for name in named:
            if name not in known:
                say(f"- не беру: {name} — кнопка этот репо не сливает")
        if not repos:
            say("В заголовке нет ни одного PR вида `Avto#5@1a2b3c4` — сливать нечего.")
            return 1
    say("### Слито" if merge else "### Готово к слиянию")
    ready, failed = 0, 0
    for name in repos:
        READ["token"] = os.environ.get("MERGE_TOKEN") if button.get(name, {}).get("private") else None
        if button.get(name, {}).get("private") and not READ["token"]:
            say(f"- не прочитал {name}: репо закрытое, а ключа `MERGE_TOKEN` нет")
            continue
        try:
            ready += one_repo(f"{os.environ['OWNER']}/{name}", merge, say, named.get(name))
        except RuntimeError as error:
            failed += 1
            say(f"- не прочитал {name}: {error}")
        finally:
            READ["token"] = None
    say(f"\nВсего {'слито' if merge else 'готово'}: {ready}.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

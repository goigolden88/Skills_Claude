#!/usr/bin/env python3
"""Класс правки PR по путям (Ш-260 Штаба): важность проверок и «тень» автослияния.

Без Claude и без сети: на входе — список файлов PR из GitHub, текст и метки задачи,
ответ ревьюера; правила — auto/rules.json этого же репо (не PR и не проекта: исполнитель
их не перепишет). Модель важность проверки может только поднять, не опустить.

  classes.py floor  <вход.json>   — нижняя граница важности и почему (пусто — нет)
  classes.py checks <вход.json>   — раздел «Проверить человеку» для вердикта
  classes.py shadow <вход.json>   — «Тень»: слил бы скрипт или нет, и почему

Вход: {"repo": "Avto", "files": [{filename, status, additions, deletions, previous_filename}],
       "labels": [...], "body": "текст задачи", "result": {ответ ревьюера}}.
Правила: AUTO_RULES или ../auto/rules.json.
"""
import json
import os
import re
import sys

WEIGHTS = ["мелкая", "важная", "критическая"]
HERE = os.path.dirname(os.path.abspath(__file__))


def load_rules():
    path = os.environ.get("AUTO_RULES") or os.path.join(HERE, "..", "auto", "rules.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def heavier(a, b):
    return a if WEIGHTS.index(a) >= WEIGHTS.index(b) else b


OLD_CHECKS = "правит или убирает прежние проверки"
NUMBERS = "счёт и числа"


def classify(file, rules, repo):
    """(класс, почему, важность): А — тексты, вид, новые тесты; Б — экран; В — только человек.

    Путь, которого правила не знают, — В: завысить риск дешевле, чем занизить."""
    names = [file["filename"]] + ([file["previous_filename"]] if file.get("previous_filename") else [])
    own = rules["repos"].get(repo, {})
    if all(re.search(rules["checks"], name) for name in names):
        # Новый тест и дописанный — А; строка старой проверки убрана или заменена — человеку.
        if file.get("status") != "removed" and not file.get("deletions"):
            return "А", "", "мелкая"
        return "В", OLD_CHECKS, "мелкая"
    for rule in rules["never"]:
        if any(re.search(rule["re"], name) for name in names):
            return "В", rule["why"], rule["weight"]
    if all(re.search(rules["text"], name) for name in names):
        return "А", "", "мелкая"
    code = any(re.search(r"\.(tsx?|mjs|js)$", name) for name in names)
    if code and file.get("writes", False) is not False:
        why = "пишет в хранилище" if file["writes"] else "дифф не показан — файл слишком большой"
        return "В", why, "критическая" if file["writes"] else "важная"
    if own.get("money") and any(re.search(own["money"], name) for name in names):
        return "В", NUMBERS, "критическая"
    if all(re.search(rules["screen"], name) for name in names):
        return "Б", "логика экрана", "мелкая"
    return "В", "путь, которого правила не знают", "важная"


def look(data, rules):
    """Сводка по всем файлам: худший класс, причины с файлами, нижняя граница важности."""
    worst, floor, why = "А", None, {}
    for file in data["files"]:
        kind, reason, weight = classify(file, rules, data["repo"])
        if "АБВ".index(kind) > "АБВ".index(worst):
            worst = kind
        if kind != "А":
            why.setdefault((kind, reason), []).append(file["filename"])
        if weight != "мелкая":
            floor = (heavier(floor[0], weight) if floor else weight, (floor[1] if floor else []) + [reason])
    if floor:
        floor = (floor[0], list(dict.fromkeys(floor[1])))
    return worst, floor, why


def checks(data, rules):
    """Проверки человека: от ревьюера; граница по путям поднимает одну, самую важную из названных.

    Поднимать все нельзя: критично всё — важность ничего не говорит (`Trapeza#116`: пять из пяти).

    Ревьюер проверок не назвал, а граница есть — одна проверка от скрипта: промолчать — тоже занизить."""
    _, floor, _ = look(data, rules)
    out = []
    for each in (data.get("result") or {}).get("checks") or []:
        text = " ".join(str(each.get("text", "")).split())
        if not text:
            continue
        weight = each.get("weight") if each.get("weight") in WEIGHTS else "важная"
        out.append((weight, text))
    if floor and not out:
        out.append((floor[0], f"правка трогает: {', '.join(floor[1])} — после обновления открыть приложение, "
                              "записи и числа на месте"))
    out.sort(key=lambda each: -WEIGHTS.index(each[0]))
    if floor and out:
        out[0] = (heavier(out[0][0], floor[0]), out[0][1])
    return out


def migration(body):
    """Миграция из блока «Решение» задачи: «Нет» — не держит; названа — держит."""
    found = re.findall(r"^[\s>*-]*Миграция[^.:\n]{0,40}[.:]\**[.:]?[ \t]*(.*)$", body or "", re.M | re.I)
    return any(not re.match(r"(нет|не нужна|не требуется|без миграции)\b", each.strip(), re.I) for each in found)


def shadow(data, rules):
    """(слил бы: «А», «Б» или пусто; причины «нет»). Сливает по-прежнему человек.

    Вопрос — «можно ли отменить, если ошиблись» (Ш-281 Штаба): счёт на экране отменяет возврат PR,
    испорченную запись — нет. Прежние проверки не держат, если ревьюер прямо ответил «не ослаблены»."""
    own = rules["repos"].get(data["repo"])
    if own is None:
        return "", ["для репо нет правил"]
    if own.get("closed"):
        return "", [own["closed"] + " — никогда само"]
    worst, _, why = look(data, rules)
    result = data.get("result")
    no = []
    if own.get("hold"):
        no.append(own["hold"])
    for (kind, reason), files in why.items():
        if reason == OLD_CHECKS:
            answer = ((result or {}).get("weakened") or {}).get("answer")
            if answer != "нет":
                no.append("прежние проверки ослаблены" if answer == "да"
                          else "ревьюер не ответил, ослаблены ли прежние проверки")
        elif kind == "В" and reason != NUMBERS:
            more = f" и ещё {len(files) - 1}" if len(files) > 1 else ""
            no.append(f"{reason} (`{files[0]}`{more})")
    if own.get("live"):
        no.append("живая игра с сервером")
    lines = sum((f.get("additions") or 0) + (f.get("deletions") or 0) for f in data["files"])
    if lines > rules["limits"]["lines"]:
        no.append(f"строк {lines}, предел {rules['limits']['lines']}")
    if "нужно-решение" in data.get("labels", []):
        no.append("задача ждёт решения")
    if migration(data.get("body")):
        no.append("в задаче есть миграция данных")
    if result is not None:
        if result.get("verdict") != "можно-сливать" or any(
                each.get("severity") == "блокирует" for each in result.get("findings") or []):
            no.append("ревьюер против")
        # Вес самого ревьюера, без границы по путям: данные и так держат, а счёт на экране — нет.
        if any(each.get("weight") == "критическая" for each in result.get("checks") or []):
            no.append("нужна проверка человека — критическая")
    return ("" if no else "А" if worst == "А" else "Б"), no


def main(argv):
    if len(argv) != 2 or argv[0] not in ("floor", "checks", "shadow"):
        print(__doc__, file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as f:
        data = json.load(f)
    rules = load_rules()
    if argv[0] == "floor":
        _, floor, _ = look(data, rules)
        print(f"{floor[0]}\t{', '.join(floor[1])}" if floor else "", end="")
    elif argv[0] == "checks":
        found = checks(data, rules)
        if found:
            print("**Проверить человеку:**\n" + "\n".join(f"* {weight}: {text}" for weight, text in found))
    else:
        would, no = shadow(data, rules)
        kind = {"А": "тексты, вид, новые проверки", "Б": "экран и счёт на нём"}.get(would)
        print(f"слил бы, класс {would} — {kind}" if would else "не слил бы: " + "; ".join(no[:4])
              + (f"; и ещё {len(no) - 4}" if len(no) > 4 else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

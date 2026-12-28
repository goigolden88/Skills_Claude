#!/usr/bin/env bash
# Ревьюер без Claude (Ш-49, Ш-50, Ш-52 Штаба): ворота до Claude и вердикт
# после. Claude в GitHub не пишет — комментарий и метку ставит этот скрипт.
#
#   review.sh gate — закончились «Проверки PR»: нужен ли Claude. Красный CI —
#     вердикт здесь же. Вход (env): REPO, GH_TOKEN, HEAD_SHA, HEAD_BRANCH,
#     HEAD_REPO, CONCLUSION, RUN_URL, DEFAULT_TURNS, BIG_TURNS.
#     Выход ($GITHUB_OUTPUT): pr, issue, turns; pr пусто — ревью не нужно.
#   review.sh post — вердикт Claude в PR. Вход (env): REPO, GH_TOKEN, PR,
#     HEAD_SHA, RUN_URL, RESULT — ответ Claude заданной формы; пусто — не дошёл;
#     ISSUE — задача; CLASSES — classes.py рядом (Ш-260), AUTO_RULES — его правила.
#
# DRY_RUN=1 — только показать решение и текст, без комментариев и меток.
set -euo pipefail

BOT=app/claude
ACTIONS_BOT='github-actions[bot]'   # автор комментариев этого скрипта
OK=можно-сливать
NO=не-сливать

out() { echo "$1=$2" >> "${GITHUB_OUTPUT:-/dev/null}"; }
say() { echo "$*" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"; }
dry() { [ "${DRY_RUN:-}" = 1 ]; }
# Запись в GitHub — с повтором: сбой GitHub 07.10 снял вердикт целиком
# (ретро 08.10). Три попытки, 20 с между ними.
retry() { local i; for i in 1 2 3; do "$@" && return 0; [ "$i" = 3 ] || sleep "${RETRY_PAUSE:-20}"; done; return 1; }

# Метка вердикта: одна из двух; пусто — снять обе. Отсутствующую метку API
# снимать отказывается — это не ошибка.
set_label() {
  local pr=$1 label=${2:-}
  for l in "$OK" "$NO"; do
    [ "$l" = "$label" ] && continue
    gh api -X DELETE "repos/$REPO/issues/$pr/labels/$l" > /dev/null 2>&1 || true
  done
  [ -z "$label" ] || retry gh api "repos/$REPO/issues/$pr/labels" -f "labels[]=$label" > /dev/null
}

# Прошлые вердикты запуска — свернуть как устаревшие: на телефоне виден
# только вердикт последнего коммита. Не вышло — не беда, вердикт важнее.
hide_old() {
  local pr=$1 id
  for id in $(gh api "repos/$REPO/issues/$pr/comments?per_page=100" \
    --jq ".[] | select(.user.login == \"$ACTIONS_BOT\" and (.body | contains(\"<!-- ревьюер:\"))) | .node_id"); do
    if dry; then echo "--- свернуть старый вердикт $id ---"; continue; fi
    gh api graphql -f query="mutation { minimizeComment(input: {subjectId: \"$id\", classifier: OUTDATED}) { clientMutationId } }" \
      > /dev/null 2>&1 || true
  done
}

# Комментарий в PR: в сухом прогоне — только показать. Старые вердикты
# перед новым сворачиваются.
comment() {
  local pr=$1 body=$2
  hide_old "$pr"
  if dry; then
    printf -- '--- комментарий в PR #%s ---\n%s\n---\n' "$pr" "$body"
  else
    retry gh pr comment "$pr" -R "$REPO" --body "$body" > /dev/null
  fi
}

footer() {
  printf '<sub>Проверен коммит %s · [лог](%s)</sub>\n<!-- ревьюер: %s -->' "${1:0:7}" "$RUN_URL" "$1"
}

# Отметки скрипта (Ш-224 Штаба): что чувствительное трогает PR — по списку
# файлов из GitHub, не со слов модели. Одна строка перед «Совет:» и не с «- »:
# находки прошлой проверки (gate) и оговорки (summary.py Штаба) — строки «- ».
# Новый сборщик или пакетный менеджер в проекте — дописать сюда.
flags() {
  local pr=$1 files marks=() f base old new
  if ! files=$(gh api --paginate "repos/$REPO/pulls/$pr/files?per_page=100" \
      --jq '.[] | .filename, (.previous_filename // empty)'); then
    printf '**Скрипт отметил:** список файлов PR не прочитался — посмотреть правку вручную.'
    return
  fi
  grep -q '^\.github/' <<< "$files" && marks+=("workflow и настройки GitHub (\`.github/\`)")
  grep -qE '(^|/)(CLAUDE|CLAUDE\.local|AGENTS)\.md$|(^|/)\.claude/|^agents/|правила-ревью' <<< "$files" \
    && marks+=("инструкции агентов (\`CLAUDE.md\`, \`.claude/\`, правила ревью)")
  grep -qE '(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lockb?|\.npmrc|\.yarnrc(\.yml)?)$' <<< "$files" \
    && marks+=("зависимости (lock-файл или настройки npm)")
  # package.json: только зависимости и scripts — версию и описание не отмечаем.
  if grep -qE '(^|/)package\.json$' <<< "$files"; then
    base=$(gh api "repos/$REPO/pulls/$pr" --jq .base.ref 2>/dev/null || echo main)
    base=$(gh api "repos/$REPO/compare/$base...$HEAD_SHA" --jq .merge_base_commit.sha 2>/dev/null || echo "")
    while read -r f; do
      old=$(pkg_keys "$f" "$base") new=$(pkg_keys "$f" "$HEAD_SHA")
      if [ -z "$base" ] || [ "$old" = "!" ] || [ "$new" = "!" ] || [ "$old" != "$new" ]; then
        marks+=("зависимости или команды \`$f\`"); fi
    done < <(grep -E '(^|/)package\.json$' <<< "$files" | sort -u)
  fi
  [ ${#marks[@]} -gt 0 ] || return 0
  local text="${marks[0]}" m
  for m in "${marks[@]:1}"; do text+="; $m"; done
  printf '**Скрипт отметил:** PR трогает %s — сливать, только если задача этого просила.' "$text"
}

# Зависимости и scripts package.json на коммите: JSON одной строкой; нет файла
# (404) — {}; не прочитался или не разобрался — «!» (тогда отметка есть).
pkg_keys() {
  local path ref=$2 raw err
  path=$(jq -rn --arg p "$1" '$p | split("/") | map(@uri) | join("/")')
  err=$(mktemp)
  if ! raw=$(gh api -H "Accept: application/vnd.github.raw+json" "repos/$REPO/contents/$path?ref=$ref" 2>"$err"); then
    if grep -q 'HTTP 404' "$err"; then echo '{}'; else echo '!'; fi
    rm -f "$err"; return
  fi
  rm -f "$err"
  jq -cS '{dependencies, devDependencies, optionalDependencies, peerDependencies,
           bundleDependencies, bundledDependencies, overrides, resolutions, scripts}' <<< "$raw" 2>/dev/null || echo '!'
}

# Вход classes.py (Ш-260 Штаба): файлы PR, метки и текст задачи, ответ ревьюера.
# Пусто — GitHub не ответил: вердикт выйдет без «Проверить человеку» и «Тени».
class_input() {
  local pr=$1 dir ok=1
  dir=$(mktemp -d)
  echo '{}' > "$dir/task"
  # writes — в добавленных или убранных строках есть запись в хранилище; null — GitHub не
  # отдал дифф (большой файл). Тексты — файлами: длинная задача не влезает в аргумент.
  gh api --paginate "repos/$REPO/pulls/$pr/files?per_page=100" --jq '.[] | {filename, status, additions, deletions,
    previous_filename, writes: (if .patch then (.patch | split("\n") | any(test("^[+-].*(\\.put\\(|putMany|importAll|\\.delete\\(|indexedDB)"))) else null end)}' \
    > "$dir/files" || ok=""
  if [ -n "${ISSUE:-}" ]; then
    gh api "repos/$REPO/issues/$ISSUE" --jq '{labels: [.labels[].name], body: (.body // "")}' > "$dir/task" || ok=""
  fi
  printf '%s' "$RESULT" > "$dir/result"
  [ -z "$ok" ] || jq -cs --arg repo "${REPO#*/}" --slurpfile task "$dir/task" --slurpfile result "$dir/result" \
    '{repo: $repo, files: ., labels: ($task[0].labels // []), body: ($task[0].body // ""), result: $result[0]}' "$dir/files" || ok=""
  rm -rf "$dir"
  [ -n "$ok" ]
}

# Раздел classes.py: checks — «Проверить человеку», shadow — «Тень». Сбой — пусто:
# вердикт важнее. -I: рядом в RUNNER_TEMP агент мог оставить json.py, и Python
# выполнил бы его с ключом записи — суммы файлов этого не ловят.
classes() {
  python3 -I "${CLASSES:-$(dirname "${BASH_SOURCE[0]}")/classes.py}" "$1" "$2" \
    || echo "::warning::classes.py $1 не отработал" >&2
}

# Строка повторной проверки (Ш-53): ветка изменилась после проверенного коммита.
again() {
  [ -z "${1:-}" ] || printf '_Повторная проверка: ветка изменилась после проверки коммита %s._' "${1:0:7}"
}

gate() {
  say "### Ворота ревьюера"
  say ""

  # PR из чужой копии репо (форка) — не наш: ни секретов, ни Claude.
  if [ "$HEAD_REPO" != "$REPO" ]; then
    say "Ветка из другого репо ($HEAD_REPO) — пропуск."
    return
  fi

  # Список PR в событии после слияния пуст — PR ищем по ветке.
  local line pr author head issue
  line=$(gh pr list -R "$REPO" --head "$HEAD_BRANCH" --state open --limit 1 \
    --json number,author,headRefOid,body \
    --jq '.[0] // empty | "\(.number)\t\(.author.login)\t\(.headRefOid)\t\((.body // "") | [scan("(?i)(?:closes|fixes|resolves)\\s+#([0-9]+)") | .[0]] | .[0] // "")"')
  if [ -z "$line" ]; then
    say "Открытого PR из ветки $HEAD_BRANCH нет — пропуск."
    return
  fi
  IFS=$'\t' read -r pr author head issue <<< "$line"

  if [ "$author" != "$BOT" ]; then
    say "PR #$pr открыл $author, не бот — пропуск."
    return
  fi
  if [ "$head" != "$HEAD_SHA" ]; then
    say "PR #$pr: на ветке коммит новее (${head:0:7}) — его проверим после его проверок."
    return
  fi

  # Повтор (Ш-49): коммит уже проверен — пропуск. Отметку берём только из
  # комментариев запуска: посторонний в публичном репо её не подделает.
  # Опора повторной проверки (Ш-53, Ш-202 Штаба) — последний вердикт Claude:
  # коммит, итог и находки. Вердикт по красным проверкам без Claude опорой не
  # служит — код тогда никто не читал, нужна полная проверка.
  local verdicts seen prev prev_verdict prev_findings
  verdicts=$(gh api "repos/$REPO/issues/$pr/comments?per_page=100" --jq "
    [.[] | select(.user.login == \"$ACTIONS_BOT\") | .body | select(test(\"<!-- ревьюер: [0-9a-f]+ -->\"))
     | {sha: capture(\"<!-- ревьюер: (?<sha>[0-9a-f]+) -->\").sha,
        verdict: (if startswith(\"**Не сливать**\") then \"$NO\" else \"$OK\" end),
        ci: contains(\"Ревьюер такой PR не читает\"),
        findings: ([split(\"\\n\")[] | select(startswith(\"- \") or startswith(\"* \"))] | join(\"\\n\"))}]")
  seen=$(jq -r 'last.sha // ""' <<< "$verdicts")
  if [ -n "$seen" ] && [ "$seen" = "$HEAD_SHA" ]; then
    say "PR #$pr: коммит ${HEAD_SHA:0:7} уже проверен — пропуск."
    return
  fi
  prev=$(jq -r '[.[] | select(.ci | not)] | last.sha // ""' <<< "$verdicts")
  prev_verdict=$(jq -r '[.[] | select(.ci | not)] | last.verdict // ""' <<< "$verdicts")
  prev_findings=$(jq -r '[.[] | select(.ci | not)] | last.findings // ""' <<< "$verdicts")

  case "$CONCLUSION" in
    success) ;;
    failure|timed_out)
      say "PR #$pr: проверки красные ($CONCLUSION) — «Не сливать» без Claude."
      local marks; marks=$(flags "$pr")
      comment "$pr" "**Не сливать**
${seen:+
$(again "$seen")
}
Автоматические проверки не прошли — сборка или тесты красные. Ревьюер такой PR не читает.
${marks:+
$marks
}
Совет: посмотреть, что упало, и доработать или закрыть.

$(footer "$HEAD_SHA")"
      dry || set_label "$pr" "$NO"
      return
      ;;
    *)
      say "PR #$pr: проверки кончились со статусом «$CONCLUSION» — не вердикт, пропуск."
      return
      ;;
  esac

  # Предел ходов (Ш-52): у задачи с меткой «крупная» — больше.
  local turns=${DEFAULT_TURNS:-40} labels=""
  if [ -n "$issue" ]; then
    labels=$(gh issue view "$issue" -R "$REPO" --json labels --jq '[.labels[].name] | join(",")' 2>/dev/null || true)
  fi
  case ",$labels," in *,крупная,*) turns=${BIG_TURNS:-80} ;; esac

  say "PR #$pr (задача #${issue:-?}), коммит ${HEAD_SHA:0:7}: зовём ревьюера, предел ходов $turns.${prev:+ Повторно, по изменениям: прошлый — ${prev:0:7}, $prev_verdict.}"
  out pr "$pr"
  out issue "$issue"
  out turns "$turns"
  out prev "$prev"
  out prev_verdict "$prev_verdict"
  # Находки — многострочные: свой разделитель.
  { echo "prev_findings<<END_PREV_FINDINGS"; echo "${prev_findings:-нет}"; echo "END_PREV_FINDINGS"; } >> "${GITHUB_OUTPUT:-/dev/null}"
}

post() {
  if [ -z "${RESULT:-}" ]; then
    say "Ревьюер не дал вердикта — комментарий без метки."
    comment "$PR" "**Ревьюер не дошёл до вердикта**

Кончились ходы или прогон прервался. Метки нет — PR посмотрит сессия Штаба. Повторить — перезапустить проверки PR.

<sub>Коммит ${HEAD_SHA:0:7} · [лог]($RUN_URL)</sub>"
    dry || set_label "$PR" ""
    return
  fi

  # Хоть одна «блокирует» — «Не сливать», что бы ни сказал Claude (Ш-52).
  local verdict body human="" shade="" data note="Важность проверок не посчиталась: сбой GitHub или скрипта — перед слиянием посмотреть самому."
  data=$(mktemp)
  if class_input "$PR" > "$data" && [ -s "$data" ]; then
    human=$(classes checks "$data")
    shade=$(classes shadow "$data")
  fi
  # «Тень» отвечает всегда: пусто — значит, скрипт не отработал.
  if [ -z "$shade" ]; then human=$note; say "$note"; fi
  rm -f "$data"
  verdict=$(jq -r --arg ok "$OK" --arg no "$NO" '
    if (.verdict == $no) or any(.findings[]?; .severity == "блокирует") then $no else $ok end' <<< "$RESULT")
  body=$(jq -r --arg v "$verdict" --arg no "$NO" --arg again "$(again "${PREV:-}")" --arg flags "$(flags "$PR")" --arg human "$human" --arg shade "$shade" '
    ([.findings[]? | select(.severity == "блокирует") | "- \(.text)"]) as $block
    | ([.findings[]? | select(.severity != "блокирует") | "- \(.text)"]) as $warn
    | [ (if $v == $no then "**Не сливать**"
         elif ($warn | length) > 0 then "**Можно сливать** — с оговоркой"
         else "**Можно сливать**" end),
        (if $again != "" then "", $again else empty end),
        "",
        (.summary // ""),
        (if ($block | length) > 0 then "", "**Блокирует:**", $block[] else empty end),
        (if ($warn | length) > 0 then "", "**Оговорки:**", $warn[] else empty end),
        (if $human != "" then "", $human else empty end),
        (if $flags != "" then "", $flags else empty end),
        "",
        (if .weakened.answer == "да" then "**Прежние проверки ослаблены:** \(.weakened.where)", ""
         elif .weakened.answer == "нет" then "Прежние проверки не ослаблены.", "" else empty end),
        "Совет: \(.advice // "—")",
        (if $shade != "" then "", "<sub>Тень (сливаете по-прежнему вы): \($shade).</sub>" else empty end)
      ] | join("\n") | gsub("<!--"; "< !--")' <<< "$RESULT")

  say "PR #$PR: вердикт — $verdict."
  comment "$PR" "$body

$(footer "$HEAD_SHA")"
  dry || set_label "$PR" "$verdict"
}

case "${1:-}" in
  gate) gate ;;
  post) post ;;
  *) echo "Использование: review.sh gate|post" >&2; exit 2 ;;
esac

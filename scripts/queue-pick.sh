#!/usr/bin/env bash
# Очередь исполнителя (Ш-41, Ш-42 Штаба): выбрать следующую задачу и
# проверить лимиты (Ш-07, Ш-43). Работает до Claude, ходов не тратит.
#
# Вход (env): REPO, OWNER, GH_TOKEN, DEFAULT_MODEL, DEFAULT_EFFORT; DRY_RUN=1 —
# только показать выбор, без меток и комментариев.
# Выход ($GITHUB_OUTPUT): issue, model, effort, pair, branch, turns; issue пусто —
# работы нет.
set -euo pipefail

BOT=app/claude
# Лимиты — Ш-07, подняты Ш-43 и Ш-98 Штаба.
MAX_OPEN=10      # открытых PR бота во всех репо владельца
MAX_REPO_DAY=8   # PR бота за 24 часа в этом репо
MAX_ALL_DAY=10   # PR бота за 24 часа во всех репо
# Метка владельца на задаче: суточные пределы для неё не действуют (Ш-60).
# Предел открытых PR и стоп по лимиту подписки — действуют всегда.
OVER=сверх-предела
LIMIT_MARK='<!-- очередь: лимит -->'
OWNER_MARK='<!-- очередь: не владелец -->'
UNREAD_MARK='<!-- очередь: нет ответа -->'
MUTUAL_MARK='<!-- очередь: взаимное ожидание'   # + « #N -->»: о какой задаче
ACTIONS_BOT='github-actions[bot]'   # автор комментариев очереди

out() { echo "$1=$2" >> "${GITHUB_OUTPUT:-/dev/null}"; }
say() { echo "$*" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"; }
dry() { [ "${DRY_RUN:-}" = 1 ]; }

# Кто последним поставил «готово» (Ш-224 Штаба): брать задачу можно, только
# если владелец. Агент (claude[bot]) и посторонний ставят метку не за него.
# Метку от сессии Штаба GitHub пишет от владельца — проходит. События идут
# страницами — читаем все. Сбой API — «?»: пропуск без комментария.
ready_by() {
  local who
  who=$(gh api --paginate "repos/$REPO/issues/$1/events?per_page=100" \
    --jq '.[] | select(.event == "labeled" and .label.name == "готово") | .actor.login') \
    || { echo "?"; return; }
  tail -n 1 <<< "$who"
}

# «После #N» — только из строки «Очередь: после #N[, #M и #K]» текста задачи
# (ретро 26.11: Torg_Sin#114 ждал лишь первую из двух); в остальном тексте —
# просто слова (ретро 05.11: #126 и #127 ждали друг друга 73 мин). Фильтр jq:
# на входе текст задачи, на выходе номера через запятую.
DEPS_JQ='[(. // "") | split("\n")[] | select(test("Очередь")) | scan("[Пп]осле((?:(?:\\s*,\\s*|\\s+и\\s+|\\s+)#[0-9]+)+)") | .[0] | scan("#([0-9]+)") | .[0]] | join(",")'

# Ждёт ли задача $1 своей строкой «Очередь» задачу $2 (взаимное ожидание).
# Сбой API — «нет»: обычное ожидание, как без этой проверки.
waits_for() {
  local deps
  deps=$(gh api "repos/$REPO/issues/$1" --jq ".body | $DEPS_JQ" 2>/dev/null) || return 1
  [[ ",$deps," == *",$2,"* ]]
}

# Взаимное ожидание: задача $1 ждёт $2, а $2 — её. Само не сдвинется —
# сказать владельцу в задаче $1, один раз на пару (метка в комментарии).
mutual_note() {
  local mark="$MUTUAL_MARK #$2 -->" marked
  marked=$(gh api --paginate "repos/$REPO/issues/$1/comments?per_page=100" \
    --jq ".[] | select(.user.login == \"$ACTIONS_BOT\" and (.body | contains(\"$mark\"))) | .id" 2>/dev/null || echo "?")
  if [ -n "$marked" ] || dry; then return 0; fi   # уже сказано, сбой API или проба
  gh issue comment "$1" -R "$REPO" --body "Очередь задачу не берёт: она ждёт #$2 (строка «Очередь: после #$2»), а #$2 в своей строке «Очередь» ждёт эту задачу — друг друга они не дождутся. Решите, какая идёт первой, и уберите ссылку из строки «Очередь» другой; очередь проснётся при слиянии PR или новом «готово». @$OWNER

$mark" > /dev/null || true
}

# Состояние задачи из строки «Очередь: после #N» (Ш-228 Штаба). Печатает
# open, closed, missing (404: задачи нет — удалена или перенесена) или error.
# Сбой — одна повторная проба через 10 с, не больше: ошибка значит «ждать»,
# а не «закрыта» (16.11: сбой ответа о #222 пустил #223 вне очереди).
dep_state() {
  local out err i
  err=$(mktemp)
  for i in 1 2; do
    if out=$(gh api "repos/$REPO/issues/$1" --jq .state 2> "$err"); then
      rm -f "$err"
      case "$out" in open|closed) echo "$out" ;; *) echo error ;; esac
      return
    fi
    if grep -q "HTTP 404" "$err"; then rm -f "$err"; echo missing; return; fi
    [ "$i" = 1 ] && sleep 10
  done
  rm -f "$err"
  echo error
}

say "### Очередь"
say ""

# «Стоп всё» (Ш-260 Штаба): открытая задача с этой меткой в репо конвейера
# (STOP_REPO; пусто — проверки нет) — очередь ни в одном проекте ничего не берёт.
# Метку в чужом репо посторонний не поставит. Не прочиталось с трёх попыток —
# тоже стоим: ошибка здесь дороже паузы.
STOP=стоп-всё
if [ -n "${STOP_REPO:-}" ]; then
  stop=""
  for i in 1 2 3; do
    if stop=$(gh api -X GET "repos/$STOP_REPO/issues" -f state=open -f "labels=$STOP" -f per_page=1 \
        --jq '.[0].html_url // ""'); then break; fi
    stop="?"
    [ "$i" = 3 ] || sleep "${RETRY_PAUSE:-10}"
  done
  if [ "$stop" = "?" ]; then
    say "Не прочитал, стоит ли «$STOP» в $STOP_REPO, — задачу не беру. Очередь проснётся при слиянии PR или новом «готово»."
    echo "::warning title=Очередь стоит::не прочитал «$STOP» в $STOP_REPO"
    exit 0
  elif [ -n "$stop" ]; then
    say "«$STOP» открыт: $stop — задачу не беру. Закрыть его и снова поставить «готово» — пойдёт дальше."
    echo "::warning title=Стоп всё::$stop"
    exit 0
  fi
fi

# Кандидаты: «готово» без «в-работе» и «нужно-решение»; порядок — p1, p2, p3,
# без p, при равных — старший issue. Строка: номер, метки, «после #N» (DEPS_JQ).
candidates=$(gh issue list -R "$REPO" --state open --label готово --limit 100 \
  --json number,labels,body --jq '
  map(select(any(.labels[]; .name == "в-работе" or .name == "нужно-решение") | not))
  | sort_by([([.labels[].name | select(test("^p[1-3]$"))] | sort | .[0] // "p9"), .number])
  | .[]
  | "\(.number)\t\([.labels[].name] | join(","))\t\(.body | '"$DEPS_JQ"')"')

issue="" pair=no model="" effort="" branch="" over=no
waiting=0 unread="" mutual=""   # сколько задач ждут; чьё состояние не прочитано; кто ждёт друг друга
while IFS=$'\t' read -r num labels deps; do
  [ -n "$num" ] || continue
  by=$(ready_by "$num")
  if [ "${by,,}" != "${OWNER,,}" ]; then
    if [ "$by" = "?" ]; then say "- #$num: не прочитал, кто поставил «готово», — пропуск"; continue; fi
    say "- #$num: «готово» поставил ${by:-неизвестно кто}, не владелец, — пропуск"
    marked=$(gh api --paginate "repos/$REPO/issues/$num/comments?per_page=100" \
      --jq ".[] | select(.user.login == \"$ACTIONS_BOT\" and (.body | contains(\"$OWNER_MARK\"))) | .id" 2>/dev/null || echo "?")
    if [ -z "$marked" ] && ! dry; then
      gh issue comment "$num" -R "$REPO" --body "Очередь задачу не берёт: метку \`готово\` поставил ${by:-не владелец}, а не владелец репо. Задача ваша — снимите и снова поставьте \`готово\`. @$OWNER

$OWNER_MARK" > /dev/null || true
    fi
    continue
  fi
  model=""
  case ",$labels," in *,haiku,*) model=haiku ;; *,sonnet,*) model=sonnet ;; *,opus,*) model=opus ;; esac
  # Усилие (Ш-54): метка medium или xhigh, иначе — из вызова проекта.
  effort=${DEFAULT_EFFORT:-high}
  case ",$labels," in *,medium,*) effort=medium ;; *,xhigh,*) effort=xhigh ;; esac
  # Предел ходов (Ш-46): метка «крупная» — большой, иначе — обычный.
  turns=${DEFAULT_TURNS:-100} big=no
  case ",$labels," in *,крупная,*) turns=${BIG_TURNS:-200} big=yes ;; esac
  # Предел времени шага (Ш-215): 40 мин, крупной — 60; xhigh думает дольше —
  # по полчаса сверху (Ш-273: крупная на high шла 57 минут). Задание — 110.
  minutes=40
  [ "$big" = yes ] && minutes=60
  [ "$effort" = xhigh ] && minutes=$((minutes + 30))
  pair=no branch="agent/$num"
  case ",$labels," in *,пара,*) pair=yes branch="agent/$num-${model:-opus}-$effort" ;; esac

  wait="" why=""
  for dep in ${deps//,/ }; do
    # Ссылка на себя ждала бы вечно — её не ждём.
    if [ "$dep" = "$num" ]; then say "- #$num: «после #$dep» — ссылка на себя, не ждём"; continue; fi
    case "$(dep_state "$dep")" in
      closed) ;;
      open) wait=$dep
        # Открытая #dep сама ждёт эту задачу — ловим, а не стоим молча.
        # Обе в «готово» — пара одна: сказано при первой, вторую не дублируем.
        if waits_for "$dep" "$num"; then
          why=" — а #$dep в своей строке «Очередь» ждёт #$num: взаимное ожидание, само не сдвинется"
          if [[ ", $mutual," != *", #$dep ↔ #$num,"* ]]; then
            mutual="${mutual:+$mutual, }#$num ↔ #$dep"
            mutual_note "$num" "$dep"
          fi
        fi ;;
      missing) say "- #$num: задачи #$dep нет (удалена или перенесена) — её не ждём" ;;
      *) wait=$dep why=" — не прочитал её состояние (две попытки), жду"; unread="${unread:+$unread, }#$num (о #$dep)" ;;
    esac
    [ -n "$wait" ] && break
  done
  if [ -n "$wait" ]; then say "- #$num ждёт #$wait$why"; waiting=$((waiting + 1)); continue; fi

  # По ветке задачи есть открытый или слитый PR — задача сдвинута, второй раз не брать.
  # Закрытый без слияния («не сливать») не держит: владелец снова поставил «готово» — доработка (Ш-95).
  prs=$(gh pr list -R "$REPO" --head "$branch" --state all --json state --jq '[.[] | select(.state != "CLOSED")] | length')
  if [ "$prs" != 0 ]; then say "- #$num: по ветке $branch уже есть открытый или слитый PR — пропуск"; continue; fi

  over=no
  case ",$labels," in *,$OVER,*) over=yes ;; esac
  issue=$num
  break
done <<< "$candidates"

[ -z "$mutual" ] || say "Взаимное ожидание: $mutual — нужна правка строки «Очередь» одной из задач; владельцу — комментарий в задаче."

if [ -z "$issue" ]; then
  if [ -n "$unread" ]; then
    # Сбой GitHub, а не пустая очередь: сказать владельцу, раз на задачу.
    say "Задача не взята: GitHub не ответил о состоянии — $unread. Очередь проснётся при слиянии PR или новом «готово»."
    first=${unread%% *}; first=${first#\#}
    last=$(gh api "repos/$REPO/issues/$first/comments?per_page=100" --jq '.[-1].body // ""' 2>/dev/null || echo "")
    if [[ "$last" != *"$UNREAD_MARK"* ]] && ! dry; then
      gh issue comment "$first" -R "$REPO" --body "Очередь задачу не взяла: GitHub дважды не ответил, закрыта ли задача, которую она ждёт, — ждать безопаснее, чем идти вне очереди. Очередь проснётся сама при слиянии PR в этом репо; сразу — снимите и снова поставьте \`готово\`. @$OWNER

$UNREAD_MARK" > /dev/null || true
    fi
  elif [ "$waiting" -gt 0 ]; then
    say "Взять нечего: задач, ждущих другие, — $waiting."
  else
    say "Очередь пуста — работы нет."
  fi
  exit 0
fi

# Лимиты Ш-07. Прогон считается PR-ом бота (Ш-42). В этом репо — точным
# списком; в остальных — поиском GitHub, он может отставать на минуты.
since=$(date -u -d '24 hours ago' +%Y-%m-%dT%H:%M:%SZ)
here=$(gh pr list -R "$REPO" --state all --limit 100 \
  --json author,state,createdAt --jq "
  map(select(.author.login == \"$BOT\"))
  | \"\(map(select(.state == \"OPEN\")) | length) \(map(select(.createdAt >= \"$since\")) | length)\"")
read -r here_open here_day <<< "$here"
other_open=$(gh search prs --owner "$OWNER" --author "$BOT" --state open --limit 100 \
  --json repository --jq "map(select(.repository.nameWithOwner != \"$REPO\")) | length")
other_day=$(gh search prs --owner "$OWNER" --author "$BOT" --created ">=$since" --limit 100 \
  --json repository --jq "map(select(.repository.nameWithOwner != \"$REPO\")) | length")

all_open=$((here_open + other_open))
all_day=$((here_day + other_day))
say "Открытых PR бота: $all_open из $MAX_OPEN; за сутки: здесь $here_day из $MAX_REPO_DAY, всего $all_day из $MAX_ALL_DAY."

reason=""
if [ "$all_open" -ge "$MAX_OPEN" ]; then
  reason="открытых PR бота во всех репо — $all_open, предел $MAX_OPEN. Слейте или закройте PR"
elif [ "$over" = yes ] && { [ "$here_day" -ge "$MAX_REPO_DAY" ] || [ "$all_day" -ge "$MAX_ALL_DAY" ]; }; then
  say "Суточный предел достигнут, но на #$issue метка «$OVER» — идёт сверх него."
elif [ "$here_day" -ge "$MAX_REPO_DAY" ]; then
  reason="PR бота в этом репо за сутки — $here_day, предел $MAX_REPO_DAY. Подождите до завтра"
elif [ "$all_day" -ge "$MAX_ALL_DAY" ]; then
  reason="PR бота во всех репо за сутки — $all_day, предел $MAX_ALL_DAY. Подождите до завтра"
fi

if [ -n "$reason" ]; then
  say "Лимит: $reason. Задача #$issue ждёт."
  # Один комментарий на задачу, а не по одному на слот.
  last=$(gh api "repos/$REPO/issues/$issue/comments?per_page=100" --jq '.[-1].body // ""')
  if [[ "$last" != *"$LIMIT_MARK"* ]] && ! dry; then
    gh issue comment "$issue" -R "$REPO" --body "Очередь стоит: $reason. Задача ждёт: очередь проснётся сама при слиянии PR в этом репо или когда снимете и снова поставите \`готово\` на любую задачу. Не ждать суточного предела — поставьте на задачу метку \`$OVER\`, затем снимите и снова поставьте \`готово\`; предел открытых PR метка не снимает. @$OWNER

$LIMIT_MARK"
  fi
  exit 0
fi

case "$model" in
  haiku) model_id=claude-haiku-5-5 ;;
  sonnet) model_id=claude-sonnet-5-6 ;;
  opus) model_id=claude-opus-5-6 ;;
  *) model_id=$DEFAULT_MODEL ;;
esac

say "Берём #$issue: модель $model_id/$effort, предел ходов $turns и $minutes мин, ветка $branch, пара: $pair."
# «в-работе» — замок и защита от повтора: задачу, которую прогон не сдвинул,
# следующий слот не возьмёт (Ш-42).
dry || gh issue edit "$issue" -R "$REPO" --add-label в-работе > /dev/null

out issue "$issue"
out model "$model_id"
out effort "$effort"
out pair "$pair"
out branch "$branch"
out turns "$turns"
out minutes "$minutes"
out big "$big"
out over "$over"

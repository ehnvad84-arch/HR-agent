#!/usr/bin/env bash
# Обновление установки одной командой до последней версии с GitHub (one-step-upgrade, S1–S10).
# Запуск — из корня установки:
#   bash server/scripts/upgrade.sh          # покажет план и спросит подтверждение
#   bash server/scripts/upgrade.sh --yes    # без подтверждения (недостающие значения .env всё равно спросит)
# Первый раз (установка до v1.4.1, файла в каталоге нет) — из тега, как раздел 2.7 ОБНОВЛЕНИЕ_портала.md:
#   git fetch --tags origin && git show v1.4.1:server/scripts/upgrade.sh > /tmp/ruware-upgrade.sh \
#     && bash /tmp/ruware-upgrade.sh
# Порядок: ключи → корень и update.conf → запись → fetch, LATEST и CUR → повтор из тега LATEST → tmux → замок →
# план → шаги STEPS (сделанные по факту пропускаются) → отчёт в BACKUP_DIR.
# Код обновляет update.sh цели (AD-8), здесь — шаги до и после него. sudo не вызывается никогда.
# Выход: 0 — всё сделано и проверено; 3 — установлено, есть «осталось руками»; 1 — отказ или update.sh не прошёл;
# 2 — ошибка запуска или update.conf.
set -euo pipefail

YES=""
ARGS=()
SELF_PATH="$(realpath "${BASH_SOURCE[0]}")"
for a in "$@"; do
  case "$a" in
    --yes) YES=1; ARGS+=("$a") ;;
    *) echo "использование: upgrade.sh [--yes]" >&2; exit 2 ;;
  esac
done

ROOT="${RUWARE_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null)}" \
  || { echo "upgrade.sh: запускайте из каталога установки (копии репозитория)" >&2; exit 2; }
cd "$ROOT"
export GIT_SSH_COMMAND="${GIT_SSH_COMMAND:-ssh -o ConnectTimeout=20 -o BatchMode=yes}"
[ -n "${RUWARE_UPGRADE_SELF:-}" ] && trap 'rm -f "$RUWARE_UPGRADE_SELF"' EXIT

refuse() { echo "Обновление не начато, ничего не менялось: $1" >&2; exit 1; }
ver_gt() { [ "$1" != "$2" ] && [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -n 1)" = "$1" ]; }

# Корень и update.conf — как update.sh: файл есть и другим на запись закрыт (это исполняемые команды)
CONF="$ROOT/server/update.conf"
[ -f "$CONF" ] || { echo "upgrade.sh: нет $CONF — заполните по образцу server/update.conf.example" \
  "(раздел 2.6 ОБНОВЛЕНИЕ_портала.md)" >&2; exit 2; }
[ $(( 8#$(stat -c %a "$CONF") & 8#022 )) = 0 ] \
  || { echo "upgrade.sh: $CONF могут менять другие пользователи — chmod 600 $CONF" >&2; exit 2; }
# shellcheck source=/dev/null
. "$CONF"
for v in STOP_CMD START_CMD BACKUP_DIR; do
  [ -n "${!v:-}" ] || { echo "upgrade.sh: в $CONF не задан $v (раздел 2.6 ОБНОВЛЕНИЕ_портала.md)" >&2; exit 2; }
done
TEI_PORT="${TEI_PORT:-8081}"
[[ "$TEI_PORT" =~ ^[0-9]+$ ]] || { echo "upgrade.sh: TEI_PORT в $CONF — целое число" >&2; exit 2; }
ENV_FILE="${RUWARE_ENV:-$ROOT/server/.env}"

# Запись — до любых изменений (S9). Чего ещё нет, создаётся в ближайшем существующем каталоге
writable() {
  local p="$1"
  while [ ! -e "$p" ]; do p="$(dirname "$p")"; done
  [ -w "$p" ]
}
for p in "$ROOT" "$ENV_FILE" "$BACKUP_DIR"; do
  writable "$p" || refuse "нет записи в $p — запускайте под пользователем служб, владельцем установки"
done

# Версии: последняя на GitHub и текущая
git fetch -q --tags origin 8>&- || refuse "нет доступа к GitHub: сеть или ключ, раздел 2.1 ОБНОВЛЕНИЕ_портала.md"
LATEST="$(git tag --list 'v*' | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -n 1 || true)"
[ -n "$LATEST" ] || refuse "в репозитории нет версий vX.Y.Z"

# Таблица шагов — всегда от последней версии: скрипт исполняется заново из её тега
if [ -z "${RUWARE_UPGRADE_REEXEC:-}" ]; then
  self="$(mktemp "${TMPDIR:-/tmp}/ruware-upgrade.XXXXXX")"
  if git show "$LATEST:server/scripts/upgrade.sh" >"$self" 2>/dev/null; then
    exec env RUWARE_UPGRADE_REEXEC=1 RUWARE_UPGRADE_SELF="$self" RUWARE_ROOT="$ROOT" bash "$self" "${ARGS[@]}"
  fi
  rm -f "$self"
fi

[ -L server/.venv ] || refuse "server/.venv — не ссылка; сначала раздел 2 ОБНОВЛЕНИЕ_портала.md («Первый раз»)"
CUR="$(git describe --tags --exact-match HEAD 2>/dev/null)" && [[ "$CUR" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] \
  || refuse "код установки не стоит на версии vX.Y.Z (git describe --tags --exact-match) — раздел 2 ОБНОВЛЕНИЕ_портала.md"
! ver_gt v1.1.0 "$CUR" || refuse "стоит $CUR, а upgrade.sh обновляет с v1.1.0 — сначала раздел 2 ОБНОВЛЕНИЕ_портала.md"
! ver_gt "$CUR" "$LATEST" || refuse "стоит $CUR — новее последней версии на GitHub $LATEST; разберите вручную"
COMMIT="$(git rev-parse "$LATEST^{commit}")"

# tmux: обрыв SSH не прерывает обновление. Решение — до замка: exec унёс бы fd 8 в tmux, и внутренний запуск
# упёрся бы в свой же замок
if [ -z "${TMUX:-}" ] && [ -t 0 ]; then
  if command -v tmux >/dev/null; then
    in_tmux="$YES"
    if [ -z "$in_tmux" ]; then
      ans=""
      read -r -p "Запустить в tmux (обрыв SSH не прервёт обновление)? [Д/н] " ans || ans="н"
      case "$ans" in ""|[дДyY]*) in_tmux=1 ;; esac
    fi
    if [ -n "$in_tmux" ]; then
      envs=(RUWARE_UPGRADE_REEXEC=1 RUWARE_ROOT="$ROOT")
      [ -n "${RUWARE_UPGRADE_SELF:-}" ] && envs+=(RUWARE_UPGRADE_SELF="$RUWARE_UPGRADE_SELF")
      [ -n "${RUWARE_ENV:-}" ] && envs+=(RUWARE_ENV="$RUWARE_ENV")
      echo "Запускаю в tmux: сессия ruware-upgrade; после обрыва SSH — tmux attach -t ruware-upgrade"
      exec tmux new -A -s ruware-upgrade -c "$ROOT" env "${envs[@]}" bash "$SELF_PATH" "${ARGS[@]}"
    fi
  else
    echo "предупреждение: tmux нет (sudo apt install tmux) — при обрыве SSH вывод уйдёт в" \
      "$BACKUP_DIR/upgrade.log, вопросы задаваться не будут" >&2
  fi
fi

# Замок: один upgrade.sh на установку; .lock остаётся у update.sh и rollback.sh. Внешним командам — 8>&-
umask 077
mkdir -p "$BACKUP_DIR"
exec 8>"$BACKUP_DIR/.upgrade.lock"
flock -n 8 || refuse "upgrade.sh уже запущен — подключитесь к нему: tmux attach -t ruware-upgrade"

# обрыв SSH: терминала больше нет; вывод — в журнал рядом с копией базы, вопросы больше не задаются
HUP_LOG="$BACKUP_DIR/upgrade.log"
TTY_GONE=""
on_hup() {
  TTY_GONE=1
  exec >>"$HUP_LOG" 2>&1 </dev/null
  echo "== $(date '+%F %T') обрыв SSH, вывод продолжается здесь, вопросы больше не задаются"
}
trap on_hup HUP

ask() {  # вопрос «да/нет», по умолчанию — нет; нет ответа (конец ввода, обрыв) — нет
  local ans=""
  [ -z "$TTY_GONE" ] || return 1
  printf '%s ' "$1"
  read -r ans || return 1
  case "$ans" in [дДyY]*) return 0 ;; *) return 1 ;; esac
}

# hr.cli кодом установки; .env — только в окружение этого вызова (update.sh:66-72)
hr() {
  ( cd "$ROOT/server"
    if [ -f "$ENV_FILE" ]; then set -a; . "$ENV_FILE"; set +a; fi
    exec "$ROOT/server/.venv/bin/python" -m hr.cli "$@" ) 8>&-
}
# значение переменной .env — только в переменную скрипта, на экран и в отчёт не выводится
env_val() {
  [ -f "$ENV_FILE" ] || return 0
  ( set +eu; set -a; . "$ENV_FILE" >/dev/null 2>&1; printf '%s' "${!1-}" ) 8>&- || true
}
# имена переменных в файле окружения — по правилу release.py:15, значения не читаются
env_names() {
  local line
  while IFS= read -r line || [ -n "$line" ]; do
    [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*= ]] \
      && printf '%s\n' "${BASH_REMATCH[2]}"
  done
}
head_ver() { git describe --tags --exact-match HEAD 2>/dev/null || true; }

# --- Таблица шагов: шаг|с версии|раздел ОБНОВЛЕНИЕ_портала.md|что. Шаг нужен, если LATEST ≥ «с версии».
# Новый выпуск с «Ручными шагами» в CHANGELOG.md — строка здесь с проверкой «уже сделано» по факту
# или пометка «# руками vX.Y.Z: <почему>» (замок-тест).
STEPS=(
  "tei|v1.2.0|7.1|служба bge-m3 (поиск по смыслу)"
  "env|v1.1.0|7.3|строки server/.env"
  "update|v1.1.0|3|код и база (update.sh)"
  "timer_reembed_night|v1.2.0|7.4|таймер ночного пересчёта векторов"
  "timer_collect_hh_responses|v1.4.0|9.3|таймер опроса откликов hh"
  "timers_conf|v1.2.0|7.4/9.3|таймеры в TIMERS update.conf"
  "rescore_all|v1.4.0|9.4|переоценка базы, один раз"
)
declare -A TIMER_UNIT=([reembed_night]=ruware-reembed-night [collect_hh_responses]=ruware-hh-responses)

wanted_steps() {  # шаги, нужные для LATEST, по порядку
  local s name from
  for s in "${STEPS[@]}"; do
    IFS='|' read -r name from _ <<<"$s"
    ver_gt "$from" "$LATEST" || printf '%s\n' "$s"
  done
}

# Проверки «уже сделано» по факту: ST — done | need | manual | after, ST_NOTE — пояснение без значений .env
tei_url() {
  local u
  u="$(env_val EMBED_BASE_URL)"
  printf '%s' "${u:-http://127.0.0.1:$TEI_PORT/v1}"
}
tei_up() {
  local body
  body="$(curl -s -m 10 -H 'Content-Type: application/json' \
    -d '{"model":"BAAI/bge-m3","input":["проверка"]}' "${1%/}/embeddings" 8>&- 2>/dev/null)" || return 1
  [[ "$body" == *'"embedding"'* ]]
}
env_missing() {
  local have
  have=""
  [ ! -f "$ENV_FILE" ] || have="$(env_names <"$ENV_FILE")"
  { git show "$LATEST:.env.example" 2>/dev/null || true; } | env_names | while IFS= read -r n; do
    grep -qxF "$n" <<<"$have" || printf '%s\n' "$n"
  done
}
status_tei() { if tei_up "$(tei_url)"; then ST=done; else ST=need; fi; }
status_env() {
  local miss
  miss="$(env_missing)"
  if [ -z "$miss" ]; then ST=done; else ST=need; ST_NOTE="нет: $(paste -sd ' ' <<<"$miss")"; fi
}
status_update() {
  if [ "$(head_ver)" = "$LATEST" ] && [ "$(readlink server/.venv)" = ".venvs/$LATEST" ]; then ST=done; else ST=need; fi
}
status_timer() {
  if systemctl --user is-enabled -q "${TIMER_UNIT[$1]}.timer" 8>&- >/dev/null 2>&1; then ST=done; else ST=need; fi
}
status_timers_conf() {
  local s name job miss=""
  grep -q '^[[:space:]]*TIMERS=' "$CONF" || { ST=manual; ST_NOTE="в update.conf нет строки TIMERS="; return; }
  while IFS='|' read -r name _; do
    case "$name" in timer_*) job="${name#timer_}" ;; *) continue ;; esac
    [[ " ${TIMERS:-} " == *" ${TIMER_UNIT[$job]}.timer "* ]] || miss+=" ${TIMER_UNIT[$job]}.timer"
  done < <(wanted_steps)
  if [ -z "$miss" ]; then ST=done; else ST=need; ST_NOTE="нет:$miss"; fi
}
status_rescore_all() {
  # job-done есть только в коде v1.4.1 и новее — до обновления проверить нечем
  [ "$(head_ver)" = "$LATEST" ] || { ST=after; return; }
  local rc=0
  hr job-done rescore_all --after-crossing v1.4.0 >/dev/null 2>&1 || rc=$?
  case "$rc" in 0) ST=done ;; 6) ST=need ;; *) ST=manual; ST_NOTE="не проверить, сделана ли (база недоступна?)" ;; esac
}
step_status() {
  ST=""; ST_NOTE=""
  case "$1" in
    timer_*) status_timer "${1#timer_}" ;;
    *) "status_$1" ;;
  esac
}

# Отчёт: сделано / уже сделано / проверено / осталось руками (раздел)
DONE=(); ALREADY=(); CHECKED=(); MANUAL=()
left() { MANUAL+=("руками $1: $2"); }

# --- Шаг env (S5): недостающие имена из .env.example цели — вопросом по одному; значения только в файл,
# на экран, в отчёт и в журнал не выводятся. Умолчания — раздел 7.3; EMBED_BASE_URL — у ответившей службы (S4)
declare -A ENV_DEFAULTS=([EMBED_MODEL]=BAAI/bge-m3 [EMBED_TIMEOUT_S]=60 [LLM_BASE_URL]=http://10.20.10.6:11434/v1
  [LLM_MODEL]=t-lite:2.1)
ENV_CHANGED=""
env_secret() { case "$1" in DATABASE_URL|*KEY*|*SECRET*|*TOKEN*|*PASSWORD*) return 0 ;; esac; return 1; }
env_bad() {  # $1 имя, $2 значение; годно — пусто, иначе причина. Значение пишется в одинарных кавычках
  case "$2" in
    *"'"*|*\\*) printf '%s' "нельзя знаков ' и \\" ;;
    *[[:cntrl:]]*) printf 'нельзя переводов строки и управляющих знаков' ;;
    *) case "$1" in
         EMBED_BASE_URL|LLM_BASE_URL) [[ "$2" =~ ^https?://[^[:space:]]+$ ]] || printf 'нужен адрес http:// или https://' ;;
       esac ;;
  esac
}
env_append() {  # атомарно: копия .env + строка ИМЯ='значение' → 600 → поверх; прежние строки байт в байт
  local tmp
  tmp="$(mktemp "$(dirname "$ENV_FILE")/.env.upgrade.XXXXXX")"
  if [ -f "$ENV_FILE" ]; then
    cat "$ENV_FILE" >"$tmp"
    [ ! -s "$tmp" ] || [ -z "$(tail -c 1 "$tmp")" ] || printf '\n' >>"$tmp"
  fi
  printf "%s='%s'\n" "$1" "$2" >>"$tmp"
  chmod 600 "$tmp"
  mv -f "$tmp" "$ENV_FILE"
}
do_env() {
  local line n hint="" tei_ok="" dflt val why secret got
  local -A HINT=()
  local -a wrote=()
  # подсказка — ближайший комментарий над переменной в .env.example
  while IFS= read -r line || [ -n "$line" ]; do
    if [[ "$line" =~ ^[[:space:]]*#(.*)$ ]]; then
      hint="${BASH_REMATCH[1]}"
      hint="${hint#"${hint%%[![:space:]#-]*}"}"
    elif [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*= ]]; then
      HINT[${BASH_REMATCH[2]}]="$hint"
    fi
  done < <(git show "$LATEST:.env.example" 2>/dev/null || true)
  ! tei_up "$(tei_url)" || tei_ok=1
  # имена — с fd 3: stdin остаётся терминалом для ответов
  while IFS= read -r -u 3 n; do
    if [[ "$n" == EMBED_* ]] && [ -z "$tei_ok" ]; then
      left 7.3 "$n — после службы bge-m3 (7.1), поиск по смыслу пока выключен"; continue
    fi
    if [ -n "$TTY_GONE" ] || [ ! -t 0 ]; then left 7.3 "$n — нет терминала, допишите строку руками"; continue; fi
    secret=""; dflt=""
    if env_secret "$n"; then secret=1
    elif [ "$n" = EMBED_BASE_URL ]; then dflt="http://127.0.0.1:$TEI_PORT/v1"
    else dflt="${ENV_DEFAULTS[$n]-}"
    fi
    [ -z "${HINT[$n]-}" ] || printf '# %s\n' "${HINT[$n]}"
    while :; do
      val=""
      if [ -n "$secret" ]; then
        got=0; read -rs -p "$n (секрет, ввод не отображается; Enter — пропустить): " val || got=$?
        echo
      elif [ -n "$dflt" ]; then
        got=0; read -r -p "$n [$dflt]: " val || got=$?
      else
        got=0; read -r -p "$n (Enter — пропустить): " val || got=$?
      fi
      if [ "$got" != 0 ] || [ -n "$TTY_GONE" ]; then
        left 7.3 "$n — нет ответа, допишите строку руками"; break
      fi
      val="${val:-$dflt}"
      [ -n "$val" ] || { left 7.3 "$n"; break; }
      why="$(env_bad "$n" "$val")"
      [ -z "$why" ] || { echo "  не подходит: $why — ещё раз"; continue; }
      env_append "$n" "$val"
      wrote+=("$n"); ENV_CHANGED=1
      break
    done
  done 3< <(env_missing)
  [ "${#wrote[@]}" = 0 ] || DONE+=("строки server/.env: дописаны ${wrote[*]}")
}

# Действия шагов. Пока шаг не умеет сам — «осталось руками» с разделом инструкции
do_step() {  # $1 шаг, $2 раздел, $3 что
  case "$1" in
    env) do_env ;;
    *) left "$2" "$3" ;;
  esac
}

label() {
  case "$ST" in
    done) printf 'уже сделано' ;;
    need) printf 'нужно' ;;
    after) printf 'проверю после обновления' ;;
    manual) printf 'руками (раздел %s)' "$1" ;;
  esac
  [ -z "$ST_NOTE" ] || printf ' — %s' "$ST_NOTE"
}

# --- План
echo
if [ "$CUR" = "$LATEST" ]; then
  echo "Установлена последняя версия $LATEST — проверяю шаги по факту"
else
  echo "Обновление: стоит $CUR → поставлю $LATEST (коммит $COMMIT)"
fi
echo "Шаги:"
mapfile -t WANTED < <(wanted_steps)
todo=""
for s in "${WANTED[@]}"; do
  IFS='|' read -r name _ sect what <<<"$s"
  step_status "$name"
  printf '  %s: %s\n' "$what" "$(label "$sect")"
  case "$ST" in need|after) todo=1 ;; esac
done
if [ -n "$todo" ] && [ -z "$YES" ]; then
  ask "Начать? [д/Н]" || { echo "Отменено, ничего не менялось"; exit 1; }
fi

# --- Шаги: статус проверяется заново прямо перед шагом — по факту на этот момент
for s in "${WANTED[@]}"; do
  IFS='|' read -r name _ sect what <<<"$s"
  step_status "$name"
  case "$ST" in
    done) ALREADY+=("$what") ;;
    manual) left "$sect" "$what${ST_NOTE:+ — $ST_NOTE}" ;;
    need|after) do_step "$name" "$sect" "$what" ;;
  esac
done

# --- Отчёт файлом рядом с копией базы (600, хранятся 10 последних)
NOW_V="$(head_ver)"
REPORT="$BACKUP_DIR/upgrade-$(date +%Y%m%d-%H%M%S).txt"
section() {  # $1 заголовок, дальше строки
  local h="$1"
  shift
  echo "$h:"
  if [ "$#" = 0 ]; then echo "  —"; else printf '  %s\n' "$@"; fi
}
{
  echo "Обновление портала «Рувер» (upgrade.sh), $(date '+%F %T')"
  echo "было: $CUR → стало: ${NOW_V:-не на версии} (последняя $LATEST, коммит $COMMIT)"
  section "сделано" ${DONE[@]+"${DONE[@]}"}
  section "уже сделано" ${ALREADY[@]+"${ALREADY[@]}"}
  section "проверено" ${CHECKED[@]+"${CHECKED[@]}"}
  section "осталось руками (раздел ОБНОВЛЕНИЕ_портала.md)" ${MANUAL[@]+"${MANUAL[@]}"}
} >"$REPORT"
chmod 600 "$REPORT"
reports=("$BACKUP_DIR"/upgrade-*.txt)
for ((i = 0; i < ${#reports[@]} - 10; i++)); do rm -f "${reports[i]}"; done
echo
cat "$REPORT"
echo "отчёт: $REPORT"
[ "${#MANUAL[@]}" = 0 ] || exit 3
exit 0

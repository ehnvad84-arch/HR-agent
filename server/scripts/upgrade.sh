#!/usr/bin/env bash
# Обновление установки одной командой до последней версии с GitHub (one-step-upgrade, S1–S10).
# Запуск — из корня установки:
#   bash server/scripts/upgrade.sh          # покажет план и спросит подтверждение
#   bash server/scripts/upgrade.sh --yes    # без подтверждения (недостающие значения .env всё равно спросит)
# Первый раз (установка до v1.4.1, файла в каталоге нет) — из тега, как раздел 2.7 ОБНОВЛЕНИЕ_портала.md:
#   f=$(mktemp) && git fetch --tags origin && git show v1.4.1:server/scripts/upgrade.sh > "$f" && bash "$f"
# (временный файл — mktemp: общее имя в /tmp другой пользователь сервера мог бы подменить)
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

# Выход: временная копия из тега удаляется. В окне tmux (RUWARE_UPGRADE_RC) — код и причина в файл для внешней
# команды (клиент tmux выходит с 0 при любом итоге) и ожидание Enter, чтобы итог не пропал с экрана
REASON=""; REPORT=""; TTY_GONE=""
on_exit() {
  local rc=$?
  trap - EXIT
  set +e
  if [ -n "${RUWARE_UPGRADE_RC:-}" ]; then
    ( umask 077
      { echo "$rc"; [ -z "$REASON" ] || echo "причина: $REASON"
        [ -z "$REPORT" ] || [ ! -f "$REPORT" ] || echo "отчёт: $REPORT"; } >"$RUWARE_UPGRADE_RC" ) 2>/dev/null
    if [ -z "$TTY_GONE" ] && [ -t 0 ]; then
      read -r -t 3600 -p "upgrade.sh закончил (выход $rc). Enter — закрыть окно " _
      echo
    fi
  fi
  [ -z "${RUWARE_UPGRADE_SELF:-}" ] || rm -f "$RUWARE_UPGRADE_SELF"
  exit "$rc"
}
trap on_exit EXIT

refuse() { REASON="$1"; echo "Обновление не начато, ничего не менялось: $1" >&2; exit 1; }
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
# Служба bge-m3 (S4): образ и ревизия весов — константы выпуска, update.conf их не переопределяет.
# Выпуск TEI v1.9.4 от 2026-09-15 (последний CPU-выпуск не моложе двух недель на 2026-12-08, раздел 7.1);
# digest — индекс образа (linux/amd64) из реестра ghcr.io, ревизия — коммит BAAI/bge-m3 на huggingface.co
TEI_IMAGE=ghcr.io/huggingface/text-embeddings-inference
TEI_TAG=cpu-1.9.4
TEI_DIGEST=sha256:2538ea1c9640d3763b15af668039d24172d063b42337b0c27796fc2be180c78d
BGE_REVISION=5617a9f61b028005a4858fdac845db406aefb181
TEI_NAME=ruware-bge-m3
TEI_PORT="${TEI_PORT:-8081}"
[[ "$TEI_PORT" =~ ^[0-9]+$ ]] || { echo "upgrade.sh: TEI_PORT в $CONF — целое число" >&2; exit 2; }
TEI_WAIT_MIN="${TEI_WAIT_MIN:-20}"
[[ "$TEI_WAIT_MIN" =~ ^[0-9]+$ ]] || { echo "upgrade.sh: TEI_WAIT_MIN в $CONF — целое число минут" >&2; exit 2; }
if [ -z "${TEI_CPUS:-}" ]; then
  TEI_CPUS=$(( $(nproc 2>/dev/null || echo 3) - 2 ))
  [ "$TEI_CPUS" -ge 1 ] || TEI_CPUS=1
fi
[[ "$TEI_CPUS" =~ ^[0-9]+(\.[0-9]+)?$ ]] || { echo "upgrade.sh: TEI_CPUS в $CONF — число ядер" >&2; exit 2; }
if [ -z "${TEI_DATA:-}" ]; then
  if [ -d /srv/bge-m3 ] && [ -w /srv/bge-m3 ]; then TEI_DATA=/srv/bge-m3; else TEI_DATA="$HOME/ruware-bge-m3"; fi
fi
[[ "$TEI_DATA" == /* ]] || { echo "upgrade.sh: TEI_DATA в $CONF — полный путь каталога" >&2; exit 2; }
ENV_FILE="${RUWARE_ENV:-$ROOT/server/.env}"

# Запись — до любых изменений (S9). Чего ещё нет, создаётся в ближайшем существующем каталоге
writable() {
  local p="$1"
  while [ ! -e "$p" ]; do p="$(dirname "$p")"; done
  [ -w "$p" ]
}
# server/ и каталог .env — временные файлы атомарной записи .env и update.conf (mktemp рядом с файлом)
for p in "$ROOT" "$ROOT/server" "$(dirname "$ENV_FILE")" "$ENV_FILE" "$BACKUP_DIR"; do
  writable "$p" || refuse "нет записи в $p — запускайте под пользователем служб, владельцем установки"
done

# Версии: последняя на GitHub и текущая
git fetch -q --tags origin 8>&- || refuse "нет доступа к GitHub или тег переписан: сеть или ключ — раздел 2.1" \
  "ОБНОВЛЕНИЕ_портала.md; тег переписан (would clobber в git fetch) — сообщите разработчику"
LATEST="$(git tag --list 'v*' | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -n 1 || true)"
[ -n "$LATEST" ] || refuse "в репозитории нет версий vX.Y.Z"

# Таблица шагов — всегда от последней версии: скрипт исполняется заново из её тега. Код в теге другой, чем у
# запущенного, — до исполнения номер, коммит и дата тега и вопрос [д/Н] (с --yes — без вопроса): тег выбирает
# скрипт, а не человек, и чужой тег не должен исполниться до подтверждения (ревью M2)
new_tag_ok() {
  local cur short tdate ans=""
  cur="$(git describe --tags --exact-match HEAD 2>/dev/null || echo 'не на версии')"
  short="$(git rev-parse --short "$LATEST^{commit}")"
  tdate="$(git for-each-ref --format='%(creatordate:short)' "refs/tags/$LATEST")"
  echo "Обновление: стоит $cur → последняя $LATEST (коммит $short, тег от $tdate)"
  [ -z "$YES" ] || return 0
  echo "Дальше работает upgrade.sh из тега $LATEST. Сверьте номер версии с письмом разработчика."
  printf '%s ' "Запустить upgrade.sh из $LATEST? [д/Н]"
  read -r ans || ans=""
  case "$ans" in [дДyY]*) return 0 ;; esac
  echo "Отменено: код из $LATEST не запускался, ничего не менялось"
  return 1
}
if [ -z "${RUWARE_UPGRADE_REEXEC:-}" ]; then
  self="$(mktemp "${TMPDIR:-/tmp}/ruware-upgrade.XXXXXX")"
  if git show "$LATEST:server/scripts/upgrade.sh" >"$self" 2>/dev/null; then
    if ! cmp -s "$self" "$SELF_PATH" && ! new_tag_ok; then rm -f "$self"; exit 0; fi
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

# tmux: обрыв SSH не прерывает обновление. Решение — до замка, иначе внутренний запуск упёрся бы в замок внешнего.
# Клиент tmux выходит с 0 при любом итоге: код и причину внутренний запуск пишет в $BACKUP_DIR/.upgrade-rc,
# внешняя команда печатает их и выходит с этим кодом. Файла нет — окно отключили, а запуск идёт: выход 1
tmux_result() {
  local rcf="$1" rc
  local -a res=()
  if [ ! -f "$rcf" ]; then
    echo "upgrade.sh ещё идёт в tmux, итога пока нет — tmux attach -t ruware-upgrade; отчёт — раздел 0.6" >&2
    exit 1
  fi
  mapfile -t res <"$rcf"
  rm -f "$rcf"
  rc="${res[0]:-1}"
  [[ "$rc" =~ ^[0-9]+$ ]] || rc=1
  echo "upgrade.sh в tmux закончил: выход $rc"
  [ "${#res[@]}" -lt 2 ] || printf '%s\n' "${res[@]:1}"
  [ "$rc" = 0 ] || [ "${#res[@]}" -ge 2 ] || echo "причина — в окне tmux выше; отчёт — раздел 0.6"
  exit "$rc"
}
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
      rcf="$BACKUP_DIR/.upgrade-rc"
      ( umask 077; mkdir -p "$BACKUP_DIR" )
      # идущая сессия (-A подключит к ней) сама допишет свой итог — его файл не трогаем
      tmux has-session -t =ruware-upgrade 8>&- 2>/dev/null || rm -f "$rcf"
      echo "Запускаю в tmux: сессия ruware-upgrade; после обрыва SSH — tmux attach -t ruware-upgrade"
      tmux new -A -s ruware-upgrade -c "$ROOT" env "${envs[@]}" RUWARE_UPGRADE_RC="$rcf" \
        bash "$SELF_PATH" "${ARGS[@]}" || true
      tmux_result "$rcf"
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
# руками v1.3.0: проверка «Воронки» и «Отчёта» (8.2), мануалы
# руками v1.4.1: первый запуск строкой из тега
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
# Юниты таймеров (S7): описания и [Timer] — как install_autostart.sh (замок-тест), строки [Timer] через «|»
declare -A TIMER_SERVICE_DESC=(
  [reembed_night]="Рувер: ночной пересчёт векторов базы по частям, до 06:30 (S10)"
  [collect_hh_responses]="Рувер: отклики и приглашения hh по связанным вакансиям — в воронку")
declare -A TIMER_DESC=(
  [reembed_night]="Рувер: пересчёт векторов каждую ночь в 02:30 по Москве"
  [collect_hh_responses]="Рувер: отклики hh — такт раз в 15 минут (вне часов и дней опроса задача выходит без запросов)")
declare -A TIMER_SPEC=(
  [reembed_night]="OnCalendar=*-*-* 02:30:00 Europe/Moscow|Persistent=false"
  [collect_hh_responses]="OnCalendar=*:0/15|AccuracySec=1s|Persistent=false")
TIMER_SAMPLE=ruware-hh-daily.service
UNITS_DIR="$HOME/.config/systemd/user"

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
  # отметка .releases/updating — прерванный update.sh: его доводит повторный вызов (update.sh:146-157)
  if [ "$(head_ver)" = "$LATEST" ] && [ "$(readlink server/.venv)" = ".venvs/$LATEST" ] \
      && [ ! -e "$ROOT/.releases/updating" ]; then
    if [ -n "$ENV_CHANGED" ]; then ST=need; ST_NOTE="перезапуск портала: дописаны строки .env"; else ST=done; fi
  else
    ST=need
  fi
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

# --- Шаг tei (S4): служба bge-m3 в Docker без sudo. Образ — только по digest выпуска, порт — только 127.0.0.1.
# Отвечающую службу не трогаем (шаг тогда «уже сделано»); остановленный контейнер — docker start, без замены
TEI_TRIVY="не проверялся"
TEI_CREATED=""  # контейнер создан этим запуском из образа выпуска
tei_running() {  # digest образа работающей службы — docker inspect; нет Docker или контейнера — «неизвестен»
  local id rd
  if ! command -v docker >/dev/null || ! docker info >/dev/null 2>&1 8>&-; then printf 'неизвестен'; return; fi
  id="$(docker inspect -f '{{.Image}}' "$TEI_NAME" 8>&- 2>/dev/null)" && [ -n "$id" ] \
    || { printf 'неизвестен'; return; }
  rd="$(docker image inspect -f '{{range .RepoDigests}}{{println .}}{{end}}' "$id" 8>&- 2>/dev/null)" || rd=""
  if grep -qF "@$TEI_DIGEST" <<<"$rd"; then printf '%s' "$TEI_DIGEST"
  elif [[ "$rd" =~ @(sha256:[0-9a-f]{64}) ]]; then printf '%s' "${BASH_REMATCH[1]}"
  else printf 'неизвестен (образ %s без digest реестра)' "$id"
  fi
}
tei_trivy() {  # 0 — запускать, 1 — нет (CRITICAL без «д» человека)
  local out rc=0 crit high img="$TEI_IMAGE@$TEI_DIGEST"
  if ! command -v trivy >/dev/null; then
    TEI_TRIVY="не проверен: trivy нет"
    left 7.2 "проверка образа bge-m3: trivy нет — trivy image --severity CRITICAL,HIGH $img"; return 0
  fi
  # без --exit-code: находки — 0 с числами, ненулевой выход — сбой trivy (база уязвимостей, сеть)
  out="$(trivy image -q --severity CRITICAL,HIGH --format template --template '{{- $c := 0 }}{{- $h := 0 }}
{{- range . }}{{- range .Vulnerabilities }}{{- if eq .Severity "CRITICAL" }}{{- $c = add $c 1 }}{{- end }}
{{- if eq .Severity "HIGH" }}{{- $h = add $h 1 }}{{- end }}{{- end }}{{- end }}{{ $c }} {{ $h }}' "$img" 8>&-)" || rc=$?
  if [ "$rc" != 0 ] || ! [[ "$out" =~ ^([0-9]+)\ ([0-9]+)$ ]]; then
    TEI_TRIVY="не проверен: ошибка trivy"
    left 7.2 "проверка образа bge-m3: trivy не проверил (база уязвимостей?) — trivy image --severity CRITICAL,HIGH $img"
    return 0
  fi
  crit="${BASH_REMATCH[1]}"; high="${BASH_REMATCH[2]}"
  if [ "$crit" = 0 ]; then
    CHECKED+=("образ bge-m3 (trivy): CRITICAL нет")
  else
    echo "trivy: в образе bge-m3 уязвимостей CRITICAL: $crit (список — trivy image --severity CRITICAL $img)"
    if [ -z "$YES" ] && [ -t 0 ] && ask "Запустить всё равно? [д/Н]"; then
      CHECKED+=("образ bge-m3 (trivy): CRITICAL $crit — запуск принят админом (риск)")
    else
      TEI_TRIVY="critical $crit, не запущен"
      left 7.2 "образ bge-m3: CRITICAL $crit — служба не запущена, решите с разработчиком (trivy image --severity CRITICAL $img)"
      return 1
    fi
  fi
  [ "$high" = 0 ] || CHECKED+=("образ bge-m3 (trivy): HIGH $high — проверить: trivy image --severity HIGH $img")
  TEI_TRIVY="critical $crit$([ "$crit" = 0 ] || echo ' принят'), high $high"
}
tei_port_ok() {  # docker port: опубликован и только на 127.0.0.1
  local out
  out="$(docker port "$TEI_NAME" 8>&- 2>/dev/null)" && [ -n "$out" ] || return 1
  ! grep -qv -- '-> 127\.0\.0\.1:' <<<"$out"
}
tei_wait() {  # /health раз в 10 с до TEI_WAIT_MIN, затем проба /embeddings
  local end=$(( $(date +%s) + TEI_WAIT_MIN * 60 ))
  echo "Жду службу bge-m3 до $TEI_WAIT_MIN мин (первый запуск скачивает веса, около 2,3 ГБ)…"
  until curl -sf -m 5 -o /dev/null "http://127.0.0.1:$TEI_PORT/health" 8>&-; do
    [ "$(date +%s)" -lt "$end" ] || return 1
    sleep 10
  done
  tei_up "http://127.0.0.1:$TEI_PORT/v1"
}
do_tei() {
  local state created="" img="$TEI_IMAGE@$TEI_DIGEST"
  if ! command -v docker >/dev/null || ! docker info >/dev/null 2>&1 8>&-; then
    left 7.1 "служба bge-m3: Docker нет или нет прав (без sudo; пользователь в группе docker) — поиск по смыслу выключен до службы"
    return
  fi
  state="$(docker inspect -f '{{.State.Status}}' "$TEI_NAME" 8>&- 2>/dev/null)" || state=""
  if [ -n "$state" ]; then
    if [ "$state" != running ] && ! docker start "$TEI_NAME" >/dev/null 8>&-; then
      left 7.1 "служба bge-m3: контейнер $TEI_NAME ($state) не запускается — docker logs $TEI_NAME"; return
    fi
  else
    if ss -ltn 8>&- 2>/dev/null | awk -v p="$TEI_PORT" '$4 ~ ("[:.]" p "$") {f = 1} END {exit !f}'; then
      left 7.1 "порт $TEI_PORT занят другой программой — свободный порт в TEI_PORT update.conf"; return
    fi
    echo "Скачиваю образ $img ($TEI_TAG)…"
    if ! docker pull "$img" >/dev/null 8>&- && ! docker pull "$img" >/dev/null 8>&-; then
      left 7.1 "служба bge-m3: образ не скачан с ghcr.io — повторите upgrade.sh"; return
    fi
    tei_trivy || return 0
    if ! mkdir -p "$TEI_DATA"; then left 7.1 "служба bge-m3: нет каталога весов $TEI_DATA (TEI_DATA в update.conf)"; return; fi
    if ! docker run -d --name "$TEI_NAME" --restart unless-stopped -p "127.0.0.1:$TEI_PORT:80" -v "$TEI_DATA:/data" \
        --cpus "$TEI_CPUS" "$img" --model-id BAAI/bge-m3 --revision "$BGE_REVISION" >/dev/null 8>&-; then
      left 7.1 "служба bge-m3: docker run не прошёл"; return
    fi
    created=1; TEI_CREATED=1
  fi
  if ! tei_port_ok; then
    if [ -n "$created" ]; then docker rm -f "$TEI_NAME" >/dev/null 8>&- || true
    else docker stop "$TEI_NAME" >/dev/null 8>&- || true
    fi
    left 7.1 "служба bge-m3 открыта не только на 127.0.0.1 — контейнер $([ -n "$created" ] && echo удалён || echo остановлен)"
    return
  fi
  if ! tei_wait; then
    left 7.1 "служба bge-m3 не ответила за $TEI_WAIT_MIN мин — docker logs $TEI_NAME; повторный upgrade.sh доведёт"
    return
  fi
  if [ -n "$created" ]; then
    DONE+=("служба bge-m3: $img ($TEI_TAG), веса BAAI/bge-m3 $BGE_REVISION, 127.0.0.1:$TEI_PORT")
  else
    DONE+=("служба bge-m3: контейнер $TEI_NAME запущен заново, 127.0.0.1:$TEI_PORT")
  fi
}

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

# --- Шаг update (S6): update.sh текущего кода (сам повторяется из тега цели). Вывод — на экран и в отчёт;
# tee обрыв SSH переживает, update.sh обрабатывает его сам (update.sh:74-76). Выход ≠ 0 — стоп (FAILED)
FAILED=""
UPDATE_OUT=""
portal_up() {  # портал отвечает версией $1 за START_WAIT_S (как update.sh)
  local i body url="${CHECK_URL:-http://127.0.0.1:8000/api/version}" wait="${START_WAIT_S:-60}"
  [[ "$wait" =~ ^[0-9]+$ ]] || wait=60
  for ((i = 0; i <= wait; i += 2)); do
    body="$(curl -sf -m 5 "$url" 8>&- 2>/dev/null || true)"
    [[ "$body" =~ \"version\":\ *\"([^\"]*)\" ]] && [ "${BASH_REMATCH[1]}" = "$1" ] && return 0
    [ "$i" -lt "$wait" ] && sleep 2
  done
  return 1
}
do_update() {
  local rc last gone="$TTY_GONE"
  UPDATE_OUT="$(mktemp "$BACKUP_DIR/.update-out.XXXXXX")"
  echo "== update.sh $LATEST"
  set +e
  bash server/scripts/update.sh "$LATEST" 2>&1 8>&- | ( trap '' HUP; exec tee "$UPDATE_OUT" ) 8>&-
  rc="${PIPESTATUS[0]}"
  set -e
  if [ "$rc" != 0 ]; then
    last="$(grep -v '^[[:space:]]*$' "$UPDATE_OUT" | tail -n 1 || true)"
    # после обрыва SSH update.sh пишет вывод в свой журнал, а не сюда: последняя строка здесь — не причина
    [ -n "$gone" ] || [ -z "$TTY_GONE" ] || last="обрыв SSH — обновление отменено, вывод update.sh после обрыва — $BACKUP_DIR/update.log"
    left 3 "update.sh не прошёл (выход $rc): ${last:-причина — в выводе update.sh ниже}; дальнейшие шаги не выполнялись —" \
      "разберите по выводу и запустите upgrade.sh снова"
    FAILED=1
    return
  fi
  if ! grep -q 'уже установлена' "$UPDATE_OUT"; then
    if [ "$CUR" = "$LATEST" ]; then DONE+=("код и база: установка $LATEST доведена (update.sh)")
    else DONE+=("код и база: $CUR → $LATEST (update.sh)")
    fi
    return
  fi
  # версия уже стояла: портал перечитывает .env только при запуске
  if [ -z "$ENV_CHANGED" ]; then ALREADY+=("код и база: $LATEST уже установлена"); return; fi
  echo "Перезапускаю портал: дописаны строки .env"
  if eval "$STOP_CMD" 8>&- && eval "$START_CMD" 8>&- && portal_up "$LATEST"; then
    DONE+=("портал перезапущен: дописаны строки .env ($LATEST уже стояла)")
  else
    left 3 "портал перезапущен после правки .env, но не ответил версией $LATEST — проверьте службы (STOP_CMD/START_CMD)"
  fi
}

# --- Таймеры (S7): юниты по образцу действующего ruware-hh-daily.service; включённые не трогаются, есть, но
# выключен — только enable --now. install_autostart.sh не вызывается: он для сервера разработки
do_timer() {  # $1 задача, $2 раздел, $3 что
  local job="$1" sect="$2" unit="${TIMER_UNIT[$1]}" sample="" line got="" tsvc ttim spec
  local what="$3 ($unit.timer)"
  if ! command -v systemctl >/dev/null; then
    left 7.4 "$what: нет systemctl — задача hr.cli run $job своим способом"; return
  fi
  if [ -z "$(systemctl --user show -p FragmentPath --value "$unit.timer" 8>&- 2>/dev/null)" ] \
      && [ ! -e "$UNITS_DIR/$unit.timer" ]; then
    sample="$(systemctl --user show -p FragmentPath --value "$TIMER_SAMPLE" 8>&- 2>/dev/null || true)"
    if [ -z "$sample" ] || [ ! -r "$sample" ]; then
      left 7.4 "$what: нет образца $TIMER_SAMPLE (systemd пользователя) — поставьте по разделу"; return
    fi
    # нет записи в каталог юнитов — «руками», а не обрыв set -e посреди шагов без отчёта
    if ! mkdir -p "$UNITS_DIR" 2>/dev/null || [ ! -w "$UNITS_DIR" ] \
        || ! tsvc="$(mktemp "$UNITS_DIR/.$unit.service.XXXXXX" 2>/dev/null)"; then
      left "$sect" "$what: нет записи в $UNITS_DIR — поставьте по разделу"; return
    fi
    while IFS= read -r line || [ -n "$line" ]; do
      case "$line" in
        Description=*) line="Description=${TIMER_SERVICE_DESC[$job]}" ;;
        ExecStart=*"hr.cli run collect_hh_daily"*) line="${line/hr.cli run collect_hh_daily/hr.cli run $job}"; got=1 ;;
      esac
      printf '%s\n' "$line"
    done <"$sample" >"$tsvc"
    if [ -z "$got" ]; then
      rm -f "$tsvc"
      left 7.4 "$what: в образце $sample нет ExecStart с hr.cli run collect_hh_daily"; return
    fi
    IFS='|' read -r -a spec <<<"${TIMER_SPEC[$job]}"
    if ! ttim="$(mktemp "$UNITS_DIR/.$unit.timer.XXXXXX" 2>/dev/null)" \
        || ! { printf '[Unit]\nDescription=%s\n\n[Timer]\n' "${TIMER_DESC[$job]}"
               printf '%s\n' "${spec[@]}"
               printf '\n[Install]\nWantedBy=timers.target\n'; } >"$ttim" \
        || ! chmod 644 "$tsvc" "$ttim" || ! mv -f "$tsvc" "$UNITS_DIR/$unit.service" \
        || ! mv -f "$ttim" "$UNITS_DIR/$unit.timer"; then
      rm -f "$tsvc" "${ttim:-}"
      left "$sect" "$what: юниты в $UNITS_DIR не записаны — поставьте по разделу"; return
    fi
    systemctl --user daemon-reload 8>&- || true
  fi
  if systemctl --user enable --now "$unit.timer" 8>&- >/dev/null 2>&1; then
    DONE+=("$what: включён ($([ -n "$sample" ] && echo "юниты по образцу $TIMER_SAMPLE" || echo "юниты были"))")
  else
    left "$sect" "$what: systemctl --user enable --now не прошёл — systemctl --user status $unit.timer"
  fi
}

# update.conf: дописать включённые таймеры в конец строки TIMERS (одна строка вида TIMERS="…", '…' или слово);
# прежний файл — $BACKUP_DIR/update.conf.bak, новый — 600 (update.sh:44), подмена атомарно
conf_add_timers() {  # $@ — юниты; 0 — дописаны
  local line tmp q="'" re_dq re_sq re_w
  re_dq='^([[:space:]]*TIMERS=)"([^"$`\\]*)"([[:space:]]*(#.*)?)$'
  re_sq="^([[:space:]]*TIMERS=)${q}([^${q}]*)${q}([[:space:]]*(#.*)?)$"
  re_w='^([[:space:]]*TIMERS=)([A-Za-z0-9@._-]*)([[:space:]]*(#.*)?)$'
  [ "$(grep -c '^[[:space:]]*TIMERS=' "$CONF")" = 1 ] || return 1
  tmp="$(mktemp "$ROOT/server/.update.conf.XXXXXX")"
  while IFS= read -r line || [ -n "$line" ]; do
    if [[ "$line" =~ $re_sq ]]; then  # '…' — снова в одинарных: $ и ` внутри не должны раскрыться при . update.conf
      line="${BASH_REMATCH[1]}$q${BASH_REMATCH[2]:+${BASH_REMATCH[2]} }$*$q${BASH_REMATCH[3]}"
    elif [[ "$line" =~ $re_dq ]] || [[ "$line" =~ $re_w ]]; then
      line="${BASH_REMATCH[1]}\"${BASH_REMATCH[2]:+${BASH_REMATCH[2]} }$*\"${BASH_REMATCH[3]}"
    elif [[ "$line" =~ ^[[:space:]]*TIMERS= ]]; then
      rm -f "$tmp"; return 1
    fi
    printf '%s\n' "$line"
  done <"$CONF" >"$tmp"
  bash -n "$tmp" 2>/dev/null || { rm -f "$tmp"; return 1; }
  cp "$CONF" "$BACKUP_DIR/update.conf.bak" && chmod 600 "$BACKUP_DIR/update.conf.bak" \
    || { rm -f "$tmp"; return 1; }
  chmod 600 "$tmp"
  mv -f "$tmp" "$CONF"
}
do_timers_conf() {  # $1 раздел: дописываются только включённые — остановка невключённого таймера даёт ошибку
  local name job unit add=()
  while IFS='|' read -r name _; do
    case "$name" in timer_*) job="${name#timer_}" ;; *) continue ;; esac
    unit="${TIMER_UNIT[$job]}.timer"
    [[ " ${TIMERS:-} " == *" $unit "* ]] && continue
    systemctl --user is-enabled -q "$unit" 8>&- >/dev/null 2>&1 && add+=("$unit")
  done < <(wanted_steps)
  [ "${#add[@]}" != 0 ] || return 0
  if conf_add_timers "${add[@]}"; then
    TIMERS="${TIMERS:+$TIMERS }${add[*]}"
    DONE+=("update.conf: в TIMERS дописаны ${add[*]} (прежний — $BACKUP_DIR/update.conf.bak)")
  else
    left "$1" "допишите ${add[*]} в конец строки TIMERS в server/update.conf (строка не одна или не разобрать)"
  fi
}

# --- rescore_all (S7): один раз после перехода через v1.4.0 — по hr.cli job-done; обрыв SSH её не прерывает
do_rescore_all() {
  local rc=0 out
  if [ "$(head_ver)" != "$LATEST" ]; then
    left 9.4 "переоценка базы: код не на $LATEST — не проверить, сделана ли; повторите upgrade.sh"; return
  fi
  echo "Переоценка базы (rescore_all): от нескольких минут до получаса…"
  # HUP игнорирует уже сама подстановка: иначе обрыв SSH убивал её (выход 129), а переоценка шла дальше
  out="$(trap '' HUP; hr run rescore_all 2>&1)" || rc=$?
  printf '%s\n' "$out"
  if [ "$rc" = 0 ]; then
    DONE+=("переоценка базы (rescore_all):$(sed -n '2s/^[[:space:]]*/ /p' <<<"$out")")
  elif [[ "$out" == *"уже идёт"* ]]; then
    left 9.4 "переоценка базы: сейчас идёт другая задача («уже идёт») — повторите upgrade.sh через несколько минут"
  else
    left 9.4 "переоценка базы не прошла (выход $rc) — повторите upgrade.sh; не пройдёт — вывод разработчику"
  fi
}

# Действия шагов
do_step() {  # $1 шаг, $2 раздел, $3 что
  case "$1" in
    tei) do_tei ;;
    env) do_env ;;
    update) do_update ;;
    timer_*) do_timer "${1#timer_}" "$2" "$3" ;;
    timers_conf) do_timers_conf "$2" ;;
    rescore_all) do_rescore_all ;;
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
  ask "Начать? [д/Н]" || { REASON="отменено, ничего не менялось"; echo "Отменено, ничего не менялось"; exit 1; }
fi

# --- Шаги: статус проверяется заново прямо перед шагом — по факту на этот момент
declare -A STEP_RES=()  # итог шагов для журнала установки: done | already | manual | failed
for s in "${WANTED[@]}"; do
  IFS='|' read -r name _ sect what <<<"$s"
  step_status "$name"
  case "$ST" in
    done) ALREADY+=("$what"); STEP_RES[$name]=already ;;
    manual) left "$sect" "$what${ST_NOTE:+ — $ST_NOTE}"; STEP_RES[$name]=manual ;;
    need|after)
      nd="${#DONE[@]}"; nm="${#MANUAL[@]}"
      do_step "$name" "$sect" "$what"
      if [ -n "$FAILED" ]; then STEP_RES[$name]=failed
      elif [ "${#MANUAL[@]}" -gt "$nm" ]; then STEP_RES[$name]=manual
      elif [ "${#DONE[@]}" -gt "$nd" ]; then STEP_RES[$name]=done
      else STEP_RES[$name]=already
      fi ;;
  esac
  [ -z "$FAILED" ] || break  # update.sh не прошёл — дальше не идём (S6)
done

# --- Проверки (S8): кодом установки, .env — только в окружение вызова; что не прошло — «осталось руками»
# с разделом. update.sh не прошёл — не проверяем: стоит прежняя версия (S6)
manual_has() { [[ " ${MANUAL[*]-} " == *"руками $1"* ]]; }
check_version() {  # hr.cli version: код — LATEST, неприменённых миграций нет (раздел 3)
  local out rc=0 code
  out="$(hr version 2>&1)" || rc=$?
  code="$(sed -n 's/^версия кода: \(v[0-9][0-9.]*\).*/\1/p' <<<"$out" | head -n 1)"
  if [ "$code" = "$LATEST" ] && grep -qx 'неприменённых нет' <<<"$out"; then
    CHECKED+=("hr.cli version: $LATEST, неприменённых миграций нет")
  elif [ -z "$code" ]; then
    left 3 "hr.cli version не ответил (выход $rc) — база недоступна? cd server; .venv/bin/python -m hr.cli version"
  elif [ "$code" != "$LATEST" ]; then
    left 3 "hr.cli version: код $code, а не $LATEST — повторите upgrade.sh"
  else
    left 3 "hr.cli version: есть неприменённые миграции — повторите upgrade.sh; не пройдёт — вывод разработчику"
  fi
}
check_hh() {  # hh-selftest: токен, отклики (группы 1 и 3), поиск; в отчёт — только группы и счётчики (9.2)
  local out groups line
  out="$(hr hh-selftest 2>&1)" || true
  if ! grep -q '^hh отвечает, токен действует' <<<"$out"; then
    left 9.2 "hh-selftest: hh не ответил или токен не действует — пройдите hh-auth заново и повторите hh-selftest"
    return
  fi
  if grep -q '^Отклики hh через API: ЗАКРЫТЫ' <<<"$out"; then
    groups="$(sed -n 's/^Отклики hh через API: ЗАКРЫТЫ — нет групп method_access: \(.*\)\. Отклики в воронку.*/\1/p' \
      <<<"$out" | head -n 1)"
    left 9.2 "у учётки hh нет групп ${groups:-1 и 3} — отклики hh через API закрыты, доступ даёт администратор аккаунта hh"
  else
    CHECKED+=("hh-selftest: hh отвечает, отклики hh через API открыты")
  fi
  if grep -q '^Поиск по базе резюме через API: ЗАКРЫТ' <<<"$out"; then
    left 9.2 "поиск по базе резюме hh через API закрыт — нужна услуга доступа к базе резюме (вопрос к менеджеру hh)"
  fi
  while IFS= read -r line; do CHECKED+=("hh-selftest: $line"); done \
    < <(grep -E '^(Услуга API|Просмотров резюме)' <<<"$out" || true)
}
check_vectors() {  # служба векторов отвечает; адрес в .env есть (7.1, 7.3)
  local url
  url="$(env_val EMBED_BASE_URL)"
  if [ -n "$url" ] && tei_up "$url"; then
    CHECKED+=("служба векторов отвечает (EMBED_BASE_URL)")
  elif [ -z "$url" ] && tei_up "http://127.0.0.1:$TEI_PORT/v1"; then
    manual_has "7.3: EMBED_BASE_URL" || left 7.3 "EMBED_BASE_URL пуст, а служба bge-m3 отвечает — допишите" \
      "EMBED_BASE_URL='http://127.0.0.1:$TEI_PORT/v1' в server/.env и перезапустите портал"
  else
    manual_has 7.1 || left 7.1 "служба векторов не отвечает$([ -n "$url" ] && echo ' по EMBED_BASE_URL') —" \
      "docker ps, docker logs $TEI_NAME; поиск по смыслу выключен до службы"
  fi
}
check_model() {  # модель, если настроена: GET <LLM_BASE_URL>/models за 10 с, в списке LLM_MODEL (7.5).
  # Ключ — настройкой curl из stdin (-K -), не в аргументах: аргументы видны в ps
  local url key model body
  url="$(env_val LLM_BASE_URL)"
  [ -n "$url" ] || return 0
  key="$(env_val LLM_API_KEY)"; model="$(env_val LLM_MODEL)"
  key="${key//\\/\\\\}"; key="${key//\"/\\\"}"
  body="$( { [ -z "$key" ] || printf 'header = "Authorization: Bearer %s"\n' "$key"; } \
    | curl -sf -m 10 -K - "${url%/}/models" 8>&- 2>/dev/null)" || true
  key=""
  if [ -z "$body" ]; then
    left 7.5 "модель (LLM_BASE_URL) не ответила на GET /models за 10 с — объяснения пока по шаблону"
  elif grep -o '"id"[[:space:]]*:[[:space:]]*"[^"]*"' <<<"$body" | sed 's/.*"\([^"]*\)"$/\1/' \
      | grep -qxF -- "$model"; then
    CHECKED+=("модель: LLM_MODEL есть в списке моделей LLM_BASE_URL")
  else
    left 7.5 "модели из LLM_MODEL нет в списке GET /models по LLM_BASE_URL — проверьте имя модели"
  fi
}
check_timers() {  # активны таймеры, нужные по STEPS для LATEST, и все из TIMERS (7.4/9.3)
  local name u listed units=()
  while IFS='|' read -r name _; do
    case "$name" in timer_*) units+=("${TIMER_UNIT[${name#timer_}]}.timer") ;; esac
  done < <(wanted_steps)
  for u in ${TIMERS:-}; do [[ " ${units[*]-} " == *" $u "* ]] || units+=("$u"); done
  [ "${#units[@]}" != 0 ] || return 0
  if ! command -v systemctl >/dev/null; then
    left 7.4/9.3 "таймеры ${units[*]}: нет systemctl — проверьте запуск своим способом"; return
  fi
  listed="$(systemctl --user list-timers --no-legend 8>&- 2>/dev/null || true)"
  for u in "${units[@]}"; do
    if awk -v u="$u" '{for (i = 1; i <= NF; i++) if ($i == u) f = 1} END {exit !f}' <<<"$listed"; then
      CHECKED+=("таймер $u: запущен (systemctl --user list-timers)")
    else
      left 7.4/9.3 "таймер $u не запущен (нет в systemctl --user list-timers) — systemctl --user enable --now $u"
    fi
  done
}
if [ -z "$FAILED" ]; then
  check_version
  check_hh
  ver_gt v1.2.0 "$LATEST" || check_vectors
  check_model
  check_timers
fi

# Журнал установки (S4, S8): строка «upgrade» в истории задач «Схемы» — было, стало, шаги, образ, веса, trivy
NOW_V="$(head_ver)"
json_s() { local v="${1//\\/\\\\}"; v="${v//\"/\\\"}"; printf '"%s"' "$v"; }
stats="{\"from\":$(json_s "$CUR"),\"to\":$(json_s "${NOW_V:-$CUR}"),\"steps\":{"
sep=""
for s in "${WANTED[@]}"; do
  IFS='|' read -r name _ <<<"$s"
  [ -n "${STEP_RES[$name]-}" ] || continue
  stats+="$sep$(json_s "$name"):$(json_s "${STEP_RES[$name]}")"; sep=","
done
# образ службы: созданной этим запуском — образ выпуска; уже работавшей — по docker inspect (S4)
if [ -n "$TEI_CREATED" ]; then TEI_RUN="$TEI_DIGEST"; else TEI_RUN="$(tei_running)"; fi
stats+="},\"tei_digest\":$(json_s "$TEI_RUN"),\"tei_release_digest\":$(json_s "$TEI_DIGEST")"
stats+=",\"bge_revision\":$(json_s "$BGE_REVISION"),\"trivy\":$(json_s "$TEI_TRIVY")}"
if [ -n "$FAILED" ]; then
  hr job-record upgrade --failed --error "update.sh не прошёл" --stats "$stats" >/dev/null 2>&1 || true
elif ! hr job-record upgrade --stats "$stats" >/dev/null 2>&1; then
  left 3 "журнал установки не записан (hr.cli job-record upgrade) — база недоступна?"
fi

# --- Отчёт файлом рядом с копией базы (600, хранятся 10 последних)
# постоянные ручные шаги: их по факту не проверить; выход 3 не дают
ALWAYS="руками: 7.5, 8.2, 8.4 (если был откат через v1.3.0 — funnel-carry), 9.1 (пороги комментариев), 9.5 (расход hh\
 на следующий день), 9.6 (мануалы рекрутерам)"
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
  section "осталось руками (раздел ОБНОВЛЕНИЕ_портала.md)" ${MANUAL[@]+"${MANUAL[@]}"} "$ALWAYS"
  echo "образ bge-m3: работает $TEI_RUN; образ выпуска: $TEI_IMAGE@$TEI_DIGEST ($TEI_TAG), веса BAAI/bge-m3" \
    "$BGE_REVISION, trivy: $TEI_TRIVY"
  if [ -n "$UPDATE_OUT" ] && [ -f "$UPDATE_OUT" ]; then
    echo "вывод update.sh:"
    sed 's/^/  /' "$UPDATE_OUT"
  fi
} >"$REPORT"
chmod 600 "$REPORT"
[ -z "$UPDATE_OUT" ] || rm -f "$UPDATE_OUT"
reports=("$BACKUP_DIR"/upgrade-*.txt)
for ((i = 0; i < ${#reports[@]} - 10; i++)); do rm -f "${reports[i]}"; done
echo
cat "$REPORT"
echo "отчёт: $REPORT"
[ -z "$FAILED" ] || { REASON="update.sh не прошёл, работает прежняя версия — вывод в отчёте"; exit 1; }
[ "${#MANUAL[@]}" = 0 ] || { REASON="установлено, есть «осталось руками» — строки в отчёте"; exit 3; }
exit 0

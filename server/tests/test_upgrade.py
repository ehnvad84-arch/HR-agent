"""one-step-upgrade S1, S2, S4–S7, S9, S10: scripts/upgrade.sh на временном репозитории с тегами v1.0.0…v1.4.1.

Система не меняется: docker, systemctl, curl (кроме file://), trivy, tmux, ss и sudo — подменённые первыми в PATH,
HOME — временный; hr.cli — подменённый python; update.sh в тегах — заглушка с заданным выходом, в сквозных тестах
(фикстура up_real) — настоящий. Каждый вызов подмены пишется в журнал calls.log."""
import fcntl
import hashlib
import json
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_NOSYSTEM": "1"}
TAGS = ("v1.1.0", "v1.2.0", "v1.3.0", "v1.4.0", "v1.4.1")
ENV_EXAMPLE = """# Переменные окружения
# --- база
DATABASE_URL=postgresql://ruware:<пароль>@db:5432/ruware_hr
SECRETS_KEY=
# --- языковая модель
LLM_BASE_URL=
LLM_API_KEY=
LLM_MODEL=
# --- эмбеддинги
EMBED_BASE_URL=
EMBED_MODEL=
"""
ENV_OLD = "DATABASE_URL='postgresql://ruware:метка-секрет@127.0.0.1:5432/ruware_hr'\nSECRETS_KEY='k'\n"
ENV_FULL = ENV_OLD + ("LLM_BASE_URL=\nLLM_API_KEY=\nLLM_MODEL=\nEMBED_BASE_URL='http://127.0.0.1:8081/v1'\n"
                      "EMBED_MODEL='BAAI/bge-m3'\n")
UPDATE_STUB = """#!/usr/bin/env bash
echo "update.sh $*" >> "$CALLS"
if [ "${UPDATE_RC:-0}" != 0 ]; then
  echo "Обновление не начато, портал работает: причина-теста" >&2; exit "$UPDATE_RC"
fi
if [ "$(git describe --tags --exact-match HEAD 2>/dev/null)" = "$1" ]; then echo "версия $1 уже установлена"; exit 0; fi
if [ -n "${UPDATE_SWITCH:-}" ]; then git checkout -q --detach "$1" && ln -sfn ".venvs/$1" server/.venv; fi
echo "Обновление прошло: $1"
"""
FAKE_PY = """#!/usr/bin/env bash
shift 2
echo "hr.cli $*" >> "$CALLS"
case "$1" in
  job-done) exit "${JOB_DONE_RC:-6}" ;;
  run) [ -z "${RUN_BUSY:-}" ] || { echo "$2: ошибка — уже идёт"; exit 1; }
       [ -z "${RUN_SLEEP:-}" ] || sleep "$RUN_SLEEP"
       echo "$2: готово"; echo "  просмотрено 5, новых 0, изменилось 2"; echo "$2" >> "$CALLS.ran" ;;
  # для настоящего update.sh: миграции (MIGRATE_SLEEP — долгая, чтобы прервать)
  migrate) [ "${2:-}" = --pending ] && exit 0
           [ -z "${MIGRATE_SLEEP:-}" ] || sleep "$MIGRATE_SLEEP"
           echo "применено: ничего, база актуальна" ;;
  version) echo "версия кода: $(cat ../VERSION) от 01.12.2026"; echo "миграций применено: 14"
           [ -z "${PENDING:-}" ] || { echo "не применены: 015_x.sql"; exit 3; }; echo "неприменённых нет" ;;
  hh-selftest) [ -z "${HH_FAIL:-}" ] || { echo "hh-selftest: токен hh не действует"; exit 1; }
       echo "hh отвечает, токен действует."; echo "Поиск по базе резюме через API: открыт."
       if [ -n "${HH_CLOSED:-}" ]; then
         echo "Отклики hh через API: ЗАКРЫТЫ — нет групп method_access: 1 «Работа с откликами», 3 «Резюме" \
           "откликнувшихся». Отклики в воронку не придут; доступ даёт администратор аккаунта hh."
       else echo "Отклики hh через API: открыты."; fi
       echo "Услуга API: Доступ к базе (api_resume_access, остаток 23000, до 2027-01-01)."
       echo "Просмотров резюме на сегодня осталось: через API 300, на сайте 50."
       [ -z "${HH_CLOSED:-}" ] || exit 1 ;;
esac
"""
# подмены системных команд: журнал вызова и ответ по переменным окружения теста
FAKES = {
    # systemctl: включённые — ENABLED и включённые подменой (файл $CALLS.enabled); юниты — в $HOME/.config/systemd/user
    "systemctl": """unit="${@: -1}"
units="$HOME/.config/systemd/user"
case " $* " in
  # активные таймеры: включённые и LISTED (по умолчанию — таймер вечернего сбора установки)
  *" list-timers "*) for u in ${ENABLED:-} ${LISTED-ruware-hh-daily.timer} $(cat "$CALLS.enabled" 2>/dev/null); do
                       echo "Tue 2026-12-08 02:30:00 MSK 5h left - - $u ${u%.timer}.service"; done ;;
  *" is-enabled "*) { [[ " ${ENABLED:-} " == *" $unit "* ]] || grep -qxF "$unit" "$CALLS.enabled" 2>/dev/null; } \\
                      && { echo enabled; exit 0; }; echo disabled; exit 1 ;;
  *" show "*) [ ! -e "$units/$unit" ] || echo "$units/$unit" ;;
  *" enable "*) echo "$unit" >> "$CALLS.enabled" ;;
esac""",
    # служба векторов отвечает: TEI_UP или контейнер «запущен» подменой docker (файл $CALLS.tei), если не TEI_SILENT
    "curl": """for a in "$@"; do case "$a" in file://*) exec {real} "$@" ;; esac; done
up="${{TEI_UP:-}}"
[ -e "$CALLS.tei" ] && [ -z "${{TEI_SILENT:-}}" ] && up=1
case " $* " in
  *"/embeddings "*) [ -n "$up" ] || exit 7
                    echo '{{"object":"list","data":[{{"object":"embedding","embedding":[0.1],"index":0}}]}}' ;;
  *"/health "*) [ -n "$up" ] || exit 7 ;;
  # модели: настройки curl (ключ) — из stdin в $CALLS.curlcfg, не в журнал вызовов
  *"/models "*) cat > "$CALLS.curlcfg"; [ -z "${{LLM_DOWN:-}}" ] || exit 7
                echo '{{"object":"list","data":[{{"id":"'"${{LLM_MODELS:-t-lite:2.1}}"'","object":"model"}}]}}' ;;
  *"/api/version "*) [ -n "${{API_VERSION:-}}" ] || exit 7; echo '{{"version":"'"$API_VERSION"'"}}' ;;
  *) exit 7 ;;
esac""",
    # tmux: как настоящий — клиент выходит с 0 при любом итоге команды в окне; сессии нет, если не TMUX_SESSION
    "tmux": """case "${1:-}" in
  new) shift ;;
  has-session) [ -n "${TMUX_SESSION:-}" ]; exit ;;
  *) exit 0 ;;
esac
while [ $# -gt 0 ]; do
  case "$1" in -A|-d) shift ;; -s) shift 2 ;; -c) cd "$2"; shift 2 ;; *) break ;; esac
done
export TMUX=fake
"$@"
exit 0
""",
    # docker: info — только с DOCKER_OK; inspect — состояние DOCKER_STATE или id образа контейнера; image inspect —
    # digest реестра DOCKER_REPO_DIGESTS; run/start «запускают» службу
    "docker": """case "${1:-}" in
  info) [ -n "${DOCKER_OK:-}" ] || { echo "permission denied" >&2; exit 1; } ;;
  inspect) [ -n "${DOCKER_STATE:-}" ] || exit 1
           case "$*" in *"{{.Image}}"*) echo sha256:0a1b2c ;; *) echo "$DOCKER_STATE" ;; esac ;;
  image) [ "${2:-}" = inspect ] && echo "${DOCKER_REPO_DIGESTS-}" ;;
  pull) [ -z "${DOCKER_PULL_FAIL:-}" ] || exit 1 ;;
  run) echo 0123abcd; touch "$CALLS.tei" ;;
  start) touch "$CALLS.tei" ;;
  port) echo "${DOCKER_PORT:-80/tcp -> 127.0.0.1:8081}" ;;
  rm|stop) rm -f "$CALLS.tei" ;;
esac""",
    # trivy: «CRITICAL HIGH» — числа находок по шаблону upgrade.sh; TRIVY_RC — сбой (база уязвимостей)
    "trivy": '[ "${TRIVY_RC:-0}" = 0 ] || exit "$TRIVY_RC"\necho "${TRIVY_CRIT:-0} ${TRIVY_HIGH:-0}"',
    "ss": 'printf "%s\\n" "${SS_OUT:-State Recv-Q Send-Q Local Address:Port Peer Address:Port}"',
    "sudo": "exit 99",
}
CHANGING = ("update.sh", " enable ", "daemon-reload", "systemctl --user start", "docker pull", "docker run",
            "docker start", "docker rm", "hr.cli run ", "sudo")


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env={**os.environ, **GIT_ENV})


def _write(path: Path, text: str, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def _release(src, tag):
    _write(src / "VERSION", tag + "\n")
    _git(src, "add", "-A")
    _git(src, "commit", "-qm", tag)
    _git(src, "tag", tag)


@pytest.fixture
def up(tmp_path):
    return _install(tmp_path)


@pytest.fixture
def up_real(tmp_path):
    """Сквозные: в тегах — настоящий update.sh; портал — START_CMD пишет версию в файл, который читает CHECK_URL."""
    return _install(tmp_path, real_update=True)


def _install(tmp_path, real_update=False):
    src = tmp_path / "src"
    _git(tmp_path, "init", "-q", "-b", "main", str(src))
    _write(src / ".gitignore", ".venv\n.venvs/\n.releases/\nupdate.conf\n.env\n")
    _write(src / "server/requirements.txt", "fastapi==1\n")
    _release(src, "v1.0.0")
    for tag in TAGS:
        update = (SCRIPTS / "update.sh").read_text(encoding="utf-8") if real_update else UPDATE_STUB
        _write(src / "server/scripts/update.sh", update + f"# {tag}\n", 0o755)
        if tag == "v1.4.1":
            shutil.copy(SCRIPTS / "upgrade.sh", src / "server/scripts/upgrade.sh")
            _write(src / ".env.example", ENV_EXAMPLE)
        _release(src, tag)
    origin = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(src), str(origin))

    root = tmp_path / "inst"
    _git(tmp_path, "clone", "-q", str(origin), str(root))
    _git(root, "checkout", "-q", "--detach", "v1.3.0")
    calls = tmp_path / "calls.log"
    req = hashlib.sha256(b"fastapi==1\n").hexdigest()
    for tag in ("v1.3.0", "v1.4.1"):
        _write(root / "server/.venvs" / tag / "bin/python", FAKE_PY, 0o755)
        # venv версии готов: update.sh не ставит его заново (PyPI в тестах не нужен)
        _write(root / "server/.venvs" / tag / ".ruware-requirements", req + "\n")
    (root / "server/.venv").symlink_to(".venvs/v1.3.0")
    _write(root / "server/.env", ENV_OLD, 0o600)
    backup = tmp_path / "backup"
    www = tmp_path / "www/api"
    portal = ""
    if real_update:  # портал «запущен» — файл версии по CHECK_URL (file:// — к настоящему curl)
        www.mkdir(parents=True)
        _write(tmp_path / "start.sh", f"""echo start >> {calls}
printf '{{"version": "%s", "date": null}}' "$(git -C {root} describe --tags --exact-match HEAD)" > {www}/version
""")
        portal = f'CHECK_URL="file://{www}/version"\nSTART_WAIT_S=0\nJOB_WAIT_MIN=0\nJOB_POLL_S=0\n'
    start = f"bash {tmp_path / 'start.sh'}" if real_update else f"echo start >> {calls}"
    conf = _write(root / "server/update.conf", f"""TIMERS="ruware-hh-daily.timer"
STOP_CMD="echo stop >> {calls}"
START_CMD="{start}"
BACKUP_DIR="{backup}"
{portal}""", 0o600)
    fake = tmp_path / "fakebin"
    real_curl = shutil.which("curl")
    for name, body in FAKES.items():
        body = body.format(real=real_curl) if name == "curl" else body
        _write(fake / name, f'#!/usr/bin/env bash\necho "{name} $*" >> "$CALLS"\n{body}\n', 0o755)

    def env_of(env):
        return {"PATH": f"{fake}:{os.environ['PATH']}", "HOME": str(tmp_path / "home"), "TMPDIR": str(tmp_path),
                "CALLS": str(calls), "LANG": "C.UTF-8", **GIT_ENV, **env}

    def run(*args, script=SCRIPTS / "upgrade.sh", input=None, **env):
        # stdin — не терминал, даже если pytest запущен из терминала
        p = subprocess.run(["bash", str(script), *args], cwd=root, env=env_of(env), capture_output=True, text=True,
                           input=input if input is not None else "", timeout=60)
        return p.returncode, p.stdout + p.stderr

    def head():
        return subprocess.run(["git", "describe", "--tags", "--exact-match", "HEAD"], cwd=root,
                              capture_output=True, text=True).stdout.strip()

    run.root, run.src, run.origin, run.calls, run.backup, run.conf = root, src, origin, calls, backup, conf
    run.fake, run.env_of, run.head = fake, env_of, head
    return run


def _calls(up):
    return up.calls.read_text(encoding="utf-8") if up.calls.exists() else ""


def _changes(up):
    return [line for line in _calls(up).splitlines() if any(c in line for c in CHANGING)]


def _unchanged(up):
    assert _changes(up) == []
    assert up.head() == "v1.3.0"
    assert (up.root / "server/.env").read_text(encoding="utf-8") == ENV_OLD
    assert os.readlink(up.root / "server/.venv") == ".venvs/v1.3.0"


def _at_latest(up):
    """Установка уже на v1.4.1: код, ссылка venv, .env со всеми именами."""
    _git(up.root, "checkout", "-q", "--detach", "v1.4.1")
    (up.root / "server/.venv").unlink()
    (up.root / "server/.venv").symlink_to(".venvs/v1.4.1")
    (up.root / "server/.env").write_text(ENV_FULL, encoding="utf-8")


def _pty(up, args, answers=(), *, path=None, **env):
    """Запуск в терминале: ответы — по появлению вопроса в выводе. Возврат: код, вывод."""
    e = up.env_of(env)
    if path:
        e["PATH"] = path
    master, slave = pty.openpty()
    p = subprocess.Popen(["bash", str(SCRIPTS / "upgrade.sh"), *args], cwd=up.root, env=e, stdin=slave,
                         stdout=slave, stderr=slave, start_new_session=True)
    os.close(slave)
    out, pos, todo = b"", 0, list(answers)
    deadline = time.time() + 60
    while time.time() < deadline:
        if select.select([master], [], [], 0.1)[0]:
            try:
                chunk = os.read(master, 65536)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
            text = out.decode("utf-8", "replace")
            while todo and todo[0][0] in text[pos:]:
                pos = text.index(todo[0][0], pos) + len(todo[0][0])
                os.write(master, todo.pop(0)[1].encode() + b"\n")
        elif p.poll() is not None:
            break
    os.close(master)
    return p.wait(timeout=30), out.decode("utf-8", "replace")


def test_s1_plan_from_v130_to_latest(up):
    code, out = up(input="н\n")
    assert code == 1, out
    assert "стоит v1.3.0 → поставлю v1.4.1" in out
    commit = subprocess.run(["git", "rev-parse", "v1.4.1^{commit}"], cwd=up.root, capture_output=True,
                            text=True).stdout.strip()
    assert commit in out
    for what in ("служба bge-m3", "строки server/.env", "код и база", "таймер ночного пересчёта",
                 "таймер опроса откликов", "переоценка базы"):
        assert what in out
    assert "проверю после обновления" in out
    assert "Начать? [д/Н]" in out and "Отменено, ничего не менялось" in out


def test_s1_answer_no_changes_nothing(up):
    code, out = up(input="н\n")
    assert code == 1, out
    _unchanged(up)
    assert not list(up.backup.glob("upgrade-*.txt"))


def test_s1_yes_no_question_report_written(up):
    code, out = up("--yes")
    assert code == 3, out
    assert "Начать?" not in out
    reports = list(up.backup.glob("upgrade-*.txt"))
    assert len(reports) == 1
    assert reports[0].stat().st_mode & 0o777 == 0o600
    text = reports[0].read_text(encoding="utf-8")
    assert "было: v1.3.0" in text and "осталось руками" in text
    assert f"отчёт: {reports[0]}" in out
    assert "метка-секрет" not in out and "метка-секрет" not in text and "метка-секрет" not in _calls(up)
    assert not list(up.root.parent.glob("ruware-upgrade.*")), "временная копия из тега удаляется"


def test_s1_reports_keep_last_ten(up):
    up.backup.mkdir()
    for i in range(12):
        _write(up.backup / f"upgrade-20260101-0000{i:02d}.txt", "старый\n", 0o600)
    assert up("--yes")[0] == 3
    reports = sorted(p.name for p in up.backup.glob("upgrade-*.txt"))
    assert len(reports) == 10
    assert "upgrade-20260101-000000.txt" not in reports and "upgrade-20260101-000002.txt" not in reports


def test_s2_latest_shows_steps_by_fact(up):
    _at_latest(up)
    code, out = up(input="н\n", TEI_UP="1", ENABLED="ruware-reembed-night.timer", JOB_DONE_RC="0")
    assert code == 1, out
    assert "Установлена последняя версия v1.4.1" in out
    status = {line[2:].split(": ", 1)[0]: line.split(": ", 1)[1] for line in out.splitlines()
              if line.startswith("  ") and ": " in line}
    assert status["служба bge-m3 (поиск по смыслу)"] == "уже сделано"
    assert status["строки server/.env"] == "уже сделано"
    assert status["код и база (update.sh)"] == "уже сделано"
    assert status["таймер ночного пересчёта векторов"] == "уже сделано"
    assert status["таймер опроса откликов hh"] == "нужно"
    assert status["таймеры в TIMERS update.conf"].startswith("нужно")
    assert status["переоценка базы, один раз"] == "уже сделано"
    assert "hr.cli job-done rescore_all --after-crossing v1.4.0" in _calls(up)
    assert _changes(up) == []


def test_s2_latest_all_done_no_question(up):
    _at_latest(up)
    conf = up.conf.read_text(encoding="utf-8").replace(
        'TIMERS="ruware-hh-daily.timer"', 'TIMERS="ruware-hh-daily.timer ruware-reembed-night.timer '
        'ruware-hh-responses.timer"')
    up.conf.write_text(conf, encoding="utf-8")
    code, out = up(TEI_UP="1", ENABLED="ruware-reembed-night.timer ruware-hh-responses.timer", JOB_DONE_RC="0")
    assert code == 0, out
    assert "Установлена последняя версия v1.4.1" in out and "Начать?" not in out
    assert "нужно" not in out
    assert _changes(up) == []
    assert len(list(up.backup.glob("upgrade-*.txt"))) == 1


def test_s9_github_unavailable(up):
    _git(up.root, "remote", "set-url", "origin", str(up.root.parent / "нет.git"))
    code, out = up("--yes")
    assert code == 1, out
    assert "GitHub" in out and "2.1" in out
    _unchanged(up)


def test_s9_tag_rewritten_on_github(up):
    """m7: тег на GitHub переписан — git fetch отказывает (would clobber), в сообщении «тег переписан»."""
    _write(up.src / "server/x.txt", "другое\n")
    _git(up.src, "add", "-A")
    _git(up.src, "commit", "-qm", "переписанный")
    _git(up.src, "tag", "-f", "v1.4.1")
    _git(up.origin, "fetch", "-q", "--force", str(up.src), "refs/tags/*:refs/tags/*")
    code, out = up("--yes")
    assert code == 1, out
    assert "нет доступа к GitHub или тег переписан" in out and "2.1" in out
    _unchanged(up)


def test_first_run_line_uses_mktemp():
    """m4: строка первого запуска — во временный файл mktemp, не в общее имя /tmp/ruware-upgrade.sh."""
    root = SCRIPTS.parents[1]
    manual = (root / "ОБНОВЛЕНИЕ_портала.md").read_text(encoding="utf-8")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    v141 = changelog.split("## v1.4.1", 1)[1].split("\n## v", 1)[0]
    s02 = manual.split("### 0.2.", 1)[1].split("### 0.3.", 1)[0]
    line = ('f=$(mktemp) && git fetch --tags origin && git show v1.4.1:server/scripts/upgrade.sh > "$f" '
            '&& bash "$f"')
    for text in (s02, v141, UPGRADE_SH):
        assert "/tmp/ruware-upgrade.sh" not in text
    assert line in s02 and line in v141


@pytest.mark.parametrize("what", ["root", "server", "env", "backup"])
def test_s9_no_write_access_refused_before_changes(up, what):
    """server/ закрыт, а файл .env открыт (m1): временные файлы шагов .env и update.conf — в server/."""
    target = {"root": up.root, "server": up.root / "server", "env": up.root / "server/.env",
              "backup": up.backup}[what]
    if what == "backup":
        up.backup.mkdir()
    mode = target.stat().st_mode & 0o777
    target.chmod(0o500 if target.is_dir() else 0o400)
    try:
        code, out = up("--yes")
    finally:
        target.chmod(mode)
    assert code == 1, out
    assert f"нет записи в {target}" in out
    _unchanged(up)
    assert not (up.backup / ".upgrade.lock").exists()


def test_s9_below_v110_refused(up):
    _git(up.root, "checkout", "-q", "--detach", "v1.0.0")
    code, out = up("--yes")
    assert code == 1 and "раздел 2" in out, out
    assert _changes(up) == []


def test_s9_venv_not_symlink_refused(up):
    link = up.root / "server/.venv"
    link.unlink()
    link.mkdir()
    code, out = up("--yes")
    assert code == 1 and "не ссылка" in out and "раздел 2" in out, out
    assert _changes(up) == []


@pytest.mark.parametrize("args", [["--force"], ["--yes", "v1.4.1"], ["-y"]])
def test_unknown_key_exit_2(up, args):
    code, out = up(*args)
    assert code == 2 and "использование" in out
    assert _calls(up) == ""


def test_update_conf_missing_exit_2(up):
    up.conf.unlink()
    code, out = up("--yes")
    assert code == 2 and "2.6" in out


def test_update_conf_writable_by_others_exit_2(up):
    up.conf.chmod(0o666)
    code, out = up("--yes")
    assert code == 2 and "chmod 600" in out


def test_s10_lock_busy(up):
    up.backup.mkdir()
    with open(up.backup / ".upgrade.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, out = up("--yes")
    assert code == 1, out
    assert "tmux attach -t ruware-upgrade" in out
    _unchanged(up)


def test_s1_old_copy_runs_latest_tag_script(up):
    """Таблица шагов — от последней версии: запуск копией старой версии исполняет upgrade.sh последнего тега."""
    _write(up.src / "server/scripts/upgrade.sh",
           '#!/usr/bin/env bash\necho "upgrade.sh из тега v1.4.2, повтор=$RUWARE_UPGRADE_REEXEC $*"\n', 0o755)
    _release(up.src, "v1.4.2")
    _git(up.origin, "fetch", "-q", str(up.src), "refs/tags/*:refs/tags/*")
    code, out = up("--yes")
    assert code == 0, out
    assert "upgrade.sh из тега v1.4.2, повтор=1 --yes" in out


def _new_tag_v142(up):
    """Тег v1.4.2 на GitHub: его upgrade.sh отмечает своё исполнение файлом $CALLS.newtag."""
    _write(up.src / "server/scripts/upgrade.sh",
           '#!/usr/bin/env bash\ntouch "$CALLS.newtag"\necho "upgrade.sh из тега v1.4.2"\n', 0o755)
    _release(up.src, "v1.4.2")
    _git(up.origin, "fetch", "-q", str(up.src), "refs/tags/*:refs/tags/*")
    return up.calls.parent / "calls.log.newtag"


def test_s1_new_tag_not_executed_before_yes(up):
    """M2: код нового тега не исполняется до «д»: номер, коммит и дата тега — до вопроса; «н» — выход 0."""
    marker = _new_tag_v142(up)
    code, out = up(input="н\n")
    assert code == 0, out
    assert not marker.exists(), "код v1.4.2 исполнен до подтверждения"
    short = subprocess.run(["git", "rev-parse", "--short", "v1.4.2^{commit}"], cwd=up.src, capture_output=True,
                           text=True).stdout.strip()
    tag_date = subprocess.run(["git", "for-each-ref", "--format=%(creatordate:short)", "refs/tags/v1.4.2"],
                              cwd=up.src, capture_output=True, text=True).stdout.strip()
    assert f"стоит v1.3.0 → последняя v1.4.2 (коммит {short}, тег от {tag_date})" in out
    assert "[д/Н]" in out and "код из v1.4.2 не запускался" in out
    _unchanged(up)
    assert not list(up.root.parent.glob("ruware-upgrade.*")), "временная копия из тега удаляется"

    code, out = up(input="д\n")
    assert marker.exists() and "upgrade.sh из тега v1.4.2" in out, out


def test_s1_same_code_no_question_about_tag(up):
    """M2: в теге тот же upgrade.sh, что запущен (первый запуск строкой из тега) — вопроса о теге нет."""
    code, out = up(input="н\n")
    assert "последняя v1.4.1 (коммит" not in out and "код из v1.4.1" not in out
    assert code == 1 and "Начать? [д/Н]" in out, out


def test_s10_tty_asks_about_tmux(up):
    code, out = _pty(up, [], [("Запустить в tmux", "н"), ("Начать?", "н")])
    assert code == 1, out
    assert "Запустить в tmux (обрыв SSH не прервёт обновление)? [Д/н]" in out
    assert "tmux new" not in _calls(up)
    _unchanged(up)


def test_s10_tmux_runs_inner_without_lock_conflict(up):
    """Подменённый tmux исполняет команду: внутренний запуск идёт до плана, своего замка не встречает."""
    code, out = _pty(up, [], [("Запустить в tmux", ""), ("Начать?", "н"), ("Enter — закрыть окно", "")])
    assert code == 1, out
    assert "tmux new -A -s ruware-upgrade" in _calls(up)
    assert "уже запущен" not in out
    assert out.count("Запустить в tmux") == 1
    assert "стоит v1.3.0 → поставлю v1.4.1" in out and "Отменено" in out


def test_s10_yes_tmux_without_question(up):
    code, out = _pty(up, ["--yes"], [("LLM_BASE_URL [", ""), ("LLM_API_KEY (секрет", ""), ("LLM_MODEL [", ""),
                                     ("Enter — закрыть окно", "")])
    assert code == 3, out
    assert "Запустить в tmux" not in out
    tm = [line for line in _calls(up).splitlines() if line.startswith("tmux new")]
    assert len(tm) == 1 and tm[0].startswith("tmux new -A -s ruware-upgrade") and tm[0].endswith(" --yes")
    assert "уже запущен" not in out and "отчёт:" in out


CLOSE = "Enter — закрыть окно"


def test_s10_tmux_exit_code_reaches_outer_command(up):
    """M1: tmux-клиент выходит с 0 при любом итоге — код внутреннего прогона доходит до внешней команды
    через $BACKUP_DIR/.upgrade-rc; окно ждёт Enter; внешняя команда печатает итог и путь к отчёту."""
    code, out = _pty(up, ["--yes"], [("LLM_BASE_URL [", ""), ("LLM_API_KEY (секрет", ""), ("LLM_MODEL [", ""),
                                     (CLOSE, "")], UPDATE_RC="1")
    assert code == 1, out
    assert "upgrade.sh закончил (выход 1). Enter — закрыть окно" in out
    report = sorted(up.backup.glob("upgrade-*.txt"))
    assert len(report) == 1
    tail = out.split(CLOSE, 1)[1]
    assert "upgrade.sh в tmux закончил: выход 1" in tail and f"отчёт: {report[0]}" in tail, tail
    assert not (up.backup / ".upgrade-rc").exists()
    assert not list(up.root.parent.glob("ruware-upgrade.*")), "временная копия из тега удаляется"


def test_s10_refusal_inside_tmux_visible(up):
    """M1: отказ внутри tmux (замок занят) — внешняя команда выходит с 1 и печатает причину."""
    up.backup.mkdir()
    with open(up.backup / ".upgrade.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, out = _pty(up, [], [("Запустить в tmux", ""), (CLOSE, "")])
    assert code == 1, out
    assert "upgrade.sh закончил (выход 1)" in out
    tail = out.split(CLOSE, 1)[1]
    assert "upgrade.sh в tmux закончил: выход 1" in tail and "upgrade.sh уже запущен" in tail, tail
    _unchanged(up)


def test_s10_no_tmux_warns_and_continues(up, tmp_path):
    """tmux нет: PATH — подмены без tmux и ссылки на системные команды, кроме tmux."""
    (up.fake / "tmux").unlink()
    sysbin = tmp_path / "sysbin"
    sysbin.mkdir()
    for d in os.environ["PATH"].split(":"):
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            if name != "tmux" and not os.path.lexists(sysbin / name) and not (up.fake / name).exists():
                (sysbin / name).symlink_to(os.path.join(d, name))
    code, out = _pty(up, [], [("Начать?", "н")], path=f"{up.fake}:{sysbin}")
    assert code == 1, out
    assert "tmux нет (sudo apt install tmux)" in out
    assert "стоит v1.3.0 → поставлю v1.4.1" in out


def test_s10_hangup_at_question_goes_to_log(up):
    """Обрыв SSH на вопросе: вывод — в upgrade.log, вопрос без ответа — отказ, ничего не менялось."""
    e = up.env_of({"TMUX": "уже внутри"})
    master, slave = pty.openpty()
    p = subprocess.Popen(["bash", str(SCRIPTS / "upgrade.sh")], cwd=up.root, env=e, stdin=slave, stdout=slave,
                         stderr=slave, start_new_session=True)
    os.close(slave)
    out = b""
    deadline = time.time() + 60
    while "Начать?" not in out.decode("utf-8", "replace") and time.time() < deadline:
        if select.select([master], [], [], 0.1)[0]:
            out += os.read(master, 65536)
    os.close(master)
    os.killpg(p.pid, signal.SIGHUP)
    assert p.wait(timeout=30) == 1
    log = (up.backup / "upgrade.log").read_text(encoding="utf-8")
    assert "обрыв SSH" in log and "Отменено" in log
    _unchanged(up)


# --- S5: строки .env. Вопросы — только в терминале; TMUX задан, чтобы не было вопроса о tmux
ENV_ALL_BUT = {n: "".join(line + "\n" for line in ENV_FULL.splitlines() if not line.startswith(n + "="))
               for n in ("DATABASE_URL", "LLM_MODEL", "LLM_BASE_URL", "EMBED_BASE_URL")}


def _env_pty(up, answers, env_text=None, **env):
    if env_text is not None:
        (up.root / "server/.env").write_text(env_text, encoding="utf-8")
    return _pty(up, ["--yes"], answers, TMUX="уже внутри", **env)


def _env(up):
    return (up.root / "server/.env").read_text(encoding="utf-8")


def _report(up):
    reports = sorted(up.backup.glob("upgrade-*.txt"))
    return reports[-1].read_text(encoding="utf-8")


def test_s5_enter_takes_default_and_skips_names_without_one(up):
    code, out = _env_pty(up, [("LLM_BASE_URL [", ""), ("LLM_API_KEY (секрет", ""), ("LLM_MODEL [", ""),
                              ("EMBED_BASE_URL [", ""), ("EMBED_MODEL [", "")], TEI_UP="1")
    assert code == 3, out
    assert "EMBED_MODEL [BAAI/bge-m3]: " in out and "# эмбеддинги" in out
    assert "EMBED_BASE_URL [http://127.0.0.1:8081/v1]: " in out
    assert _env(up) == ENV_OLD + ("LLM_BASE_URL='http://10.20.10.6:11434/v1'\nLLM_MODEL='t-lite:2.1'\n"
                                  "EMBED_BASE_URL='http://127.0.0.1:8081/v1'\nEMBED_MODEL='BAAI/bge-m3'\n")
    assert (up.root / "server/.env").stat().st_mode & 0o777 == 0o600
    report = _report(up)
    assert "руками 7.3: LLM_API_KEY" in report
    assert "LLM_MODEL" in report.split("осталось руками")[0], "дописанные имена — в «сделано»"
    assert "t-lite" not in report and "10.20.10.6" not in report, "значения в отчёт не пишутся"
    assert "метка-секрет" not in out + report + _calls(up)


def test_s5_present_empty_line_not_asked(up):
    code, out = _env_pty(up, [("LLM_BASE_URL [", ""), ("LLM_MODEL [", "")], ENV_OLD + "LLM_API_KEY=\n")
    assert "LLM_API_KEY (секрет" not in out and "LLM_MODEL [" in out, out
    assert "руками 7.3: LLM_API_KEY" not in _report(up)
    assert _env(up).startswith(ENV_OLD + "LLM_API_KEY=\n")


def test_s5_secret_and_database_url_not_echoed(up):
    env_text = "".join(line + "\n" for line in ENV_FULL.splitlines()
                       if not line.startswith(("DATABASE_URL=", "SECRETS_KEY=")))
    code, out = _env_pty(up, [("DATABASE_URL (секрет", "postgresql://ruware:метка-секрет@127.0.0.1/ruware_hr"),
                              ("SECRETS_KEY (секрет", "метка-секрет-2")], env_text)
    assert "DATABASE_URL (секрет" in out and "SECRETS_KEY (секрет" in out, out
    assert out.count("DATABASE_URL (секрет") == 1, "другие *_URL проверку http(s):// не проходят"
    assert "метка-секрет" not in out
    assert "метка-секрет" not in _report(up) and "метка-секрет" not in _calls(up)
    assert _env(up) == env_text + ("DATABASE_URL='postgresql://ruware:метка-секрет@127.0.0.1/ruware_hr'\n"
                                   "SECRETS_KEY='метка-секрет-2'\n")


@pytest.mark.parametrize("name", ["EMBED_BASE_URL", "LLM_BASE_URL"])
def test_s5_base_url_only_http(up, name):
    code, out = _env_pty(up, [(f"{name} [", "10.0.0.1:8081/v1"), (f"{name} [", "ftp://10.0.0.1/v1"),
                              (f"{name} [", "https://10.0.0.1:8081/v1")], ENV_ALL_BUT[name], TEI_UP="1")
    assert out.count(f"{name} [") == 3, out
    assert "http:// или https://" in out
    assert _env(up) == ENV_ALL_BUT[name] + f"{name}='https://10.0.0.1:8081/v1'\n"


@pytest.mark.parametrize("bad", ["a'b", "a\\b", "a\x16\rb"], ids=["quote", "backslash", "newline"])
def test_s5_bad_chars_ask_again(up, bad):
    code, out = _env_pty(up, [("LLM_MODEL [", bad), ("LLM_MODEL [", "qwen-2")], ENV_ALL_BUT["LLM_MODEL"])
    assert out.count("LLM_MODEL [") == 2, out
    assert _env(up) == ENV_ALL_BUT["LLM_MODEL"] + "LLM_MODEL='qwen-2'\n"


def test_s5_value_not_executed(up, tmp_path):
    code, out = _env_pty(up, [("LLM_MODEL [", "'; touch x; '"), ("LLM_MODEL [", "$(touch x)")],
                         ENV_ALL_BUT["LLM_MODEL"])
    assert out.count("LLM_MODEL [") == 2, out
    assert _env(up) == ENV_ALL_BUT["LLM_MODEL"] + "LLM_MODEL='$(touch x)'\n"
    subprocess.run(["bash", "-c", "set -a; . ./.env; set +a; [ \"$LLM_MODEL\" = '$(touch x)' ]"],
                   cwd=up.root / "server", check=True)
    assert not [p for p in tmp_path.rglob("x")], "значение не исполнилось"


def test_s5_no_terminal_left_manual(up):
    code, out = up("--yes", TEI_UP="1")
    assert code == 3, out
    assert _env(up) == ENV_OLD
    report = _report(up)
    for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "EMBED_BASE_URL", "EMBED_MODEL"):
        assert f"руками 7.3: {name}" in report
    assert "нет терминала" in report


def test_s5_embed_not_asked_without_service(up):
    code, out = _env_pty(up, [("LLM_BASE_URL [", ""), ("LLM_API_KEY (секрет", ""), ("LLM_MODEL [", "")])
    assert "EMBED_BASE_URL [" not in out and "EMBED_MODEL [" not in out, out
    assert "EMBED_" not in _env(up)
    assert "руками 7.3: EMBED_MODEL" in _report(up)


def test_s5_second_run_asks_nothing(up):
    _env_pty(up, [("LLM_BASE_URL [", ""), ("LLM_API_KEY (секрет", "ollama"), ("LLM_MODEL [", ""),
                  ("EMBED_BASE_URL [", ""), ("EMBED_MODEL [", "")], TEI_UP="1")
    first = _env(up)
    code, out = _env_pty(up, [], TEI_UP="1")
    for name in ("LLM_BASE_URL [", "LLM_API_KEY (секрет", "LLM_MODEL [", "EMBED_BASE_URL [", "EMBED_MODEL ["):
        assert name not in out, out
    assert "строки server/.env: уже сделано" in out
    assert _env(up) == first


# --- S4: служба bge-m3. Docker и trivy — подмены; служба «отвечает», когда подменённый docker её запустил
UPGRADE_SH = (SCRIPTS / "upgrade.sh").read_text(encoding="utf-8")
TEI_IMAGE = "ghcr.io/huggingface/text-embeddings-inference"


def _const(name):
    m = re.search(rf"^{name}=(\S+)", UPGRADE_SH, re.M)
    assert m, f"нет константы {name}"
    return m.group(1)


def _docker(up):
    return [line for line in _calls(up).splitlines() if line.startswith("docker ")]


def _trivy(up):
    return [line for line in _calls(up).splitlines() if line.startswith("trivy ")]


def _path_without(up, tmp_path, name):
    """PATH: подмены без name и ссылки на системные команды, кроме name."""
    (up.fake / name).unlink()
    sysbin = tmp_path / f"sysbin-{name}"
    sysbin.mkdir()
    for d in os.environ["PATH"].split(":"):
        if not os.path.isdir(d):
            continue
        for n in os.listdir(d):
            if n != name and not os.path.lexists(sysbin / n) and not (up.fake / n).exists():
                (sysbin / n).symlink_to(os.path.join(d, n))
    return f"{up.fake}:{sysbin}"


def _conf_add(up, text):
    with up.conf.open("a", encoding="utf-8") as f:
        f.write(text)


def test_s4_constants_format():
    assert _const("TEI_IMAGE") == TEI_IMAGE
    assert re.fullmatch(r"cpu-1\.\d+(\.\d+)?", _const("TEI_TAG"))
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", _const("TEI_DIGEST"))
    assert re.fullmatch(r"[0-9a-f]{40}", _const("BGE_REVISION"))


def test_s4_conf_example_tei_commented():
    text = (SCRIPTS.parent / "update.conf.example").read_text(encoding="utf-8")
    for name in ("TEI_PORT", "TEI_DATA", "TEI_CPUS", "TEI_WAIT_MIN"):
        assert re.search(rf"^# {name}=", text, re.M), name
        assert not re.search(rf"^\s*{name}=", text, re.M), f"{name} — только закомментированным"


def test_s4_service_answers_no_docker(up):
    """Отвечающую службу не трогаем: из docker — только чтение (info, inspect для digest в отчёт)."""
    code, out = up("--yes", TEI_UP="1", DOCKER_OK="1")
    assert "служба bge-m3 (поиск по смыслу): уже сделано" in out, out
    assert [ln for ln in _docker(up) if not ln.startswith(("docker info", "docker inspect", "docker image inspect"))] \
        == [] and not _trivy(up)


OTHER_DIGEST = "sha256:" + "e" * 64


@pytest.mark.parametrize("how", ["other", "release", "no_docker", "no_container"])
def test_s4_answering_service_running_digest_in_report(up, how):
    """m6: у отвечающей службы в отчёте и журнале — digest работающего контейнера (docker inspect); без Docker или
    без контейнера — «неизвестен»; digest выпуска — отдельным полем."""
    release = _const("TEI_DIGEST")
    env = {"other": {"DOCKER_OK": "1", "DOCKER_STATE": "running", "DOCKER_REPO_DIGESTS": f"{TEI_IMAGE}@{OTHER_DIGEST}"},
           "release": {"DOCKER_OK": "1", "DOCKER_STATE": "running", "DOCKER_REPO_DIGESTS": f"{TEI_IMAGE}@{release}"},
           "no_docker": {}, "no_container": {"DOCKER_OK": "1"}}[how]
    code, out = up("--yes", TEI_UP="1", **env)
    want = {"other": OTHER_DIGEST, "release": release}.get(how, "неизвестен")
    report = _report(up)
    assert f"образ bge-m3: работает {want}; образ выпуска: {TEI_IMAGE}@{release}" in report, report
    rec = [ln for ln in _calls(up).splitlines() if ln.startswith("hr.cli job-record upgrade --stats ")]
    stats = json.loads(rec[0].split(" --stats ", 1)[1])
    assert stats["tei_digest"] == want and stats["tei_release_digest"] == release
    assert [ln for ln in _docker(up) if not ln.startswith(("docker info", "docker inspect", "docker image inspect"))] \
        == []


def test_s4_pull_and_run_by_digest_localhost_only(up):
    digest, rev = _const("TEI_DIGEST"), _const("BGE_REVISION")
    code, out = up("--yes", DOCKER_OK="1")
    assert code == 3, out
    docker = _docker(up)
    assert f"docker pull {TEI_IMAGE}@{digest}" in docker
    run = [line for line in docker if line.startswith("docker run ")]
    assert len(run) == 1, docker
    home = up.root.parent / "home"
    for part in ("-d --name ruware-bge-m3 --restart unless-stopped", "-p 127.0.0.1:8081:80",
                 f"-v {home}/ruware-bge-m3:/data", "--cpus ",
                 f"{TEI_IMAGE}@{digest} --model-id BAAI/bge-m3 --revision {rev}"):
        assert part in run[0], run[0]
    assert (home / "ruware-bge-m3").is_dir()
    for line in docker:
        if line.startswith(("docker pull", "docker run")):
            assert f"@{digest}" in line and ":cpu-" not in line, line
    assert "docker port ruware-bge-m3" in docker
    assert "sudo" not in _calls(up)
    report = _report(up)
    done = report.split("уже сделано:")[0]
    assert "служба bge-m3" in done and digest in done and rev in done
    assert "CRITICAL нет" in report.split("осталось руками")[0]
    assert "руками 7.1" not in report and "руками 7.2" not in report


def test_s4_conf_overrides_port_data_cpus(up, tmp_path):
    _conf_add(up, f'TEI_PORT=8099\nTEI_DATA="{tmp_path}/bge"\nTEI_CPUS=3\n')
    code, out = up("--yes", DOCKER_OK="1", DOCKER_PORT="80/tcp -> 127.0.0.1:8099")
    run = [line for line in _docker(up) if line.startswith("docker run ")]
    assert len(run) == 1, out
    assert "-p 127.0.0.1:8099:80" in run[0] and f"-v {tmp_path}/bge:/data" in run[0] and "--cpus 3 " in run[0]
    assert "127.0.0.1:8099/health" in _calls(up)


@pytest.mark.parametrize("bad", ["TEI_WAIT_MIN=час", "TEI_CPUS=все", "TEI_DATA=bge"])
def test_s4_conf_bad_value_exit_2(up, bad):
    _conf_add(up, bad + "\n")
    code, out = up("--yes")
    assert code == 2 and bad.split("=")[0] in out, out


@pytest.mark.parametrize("how", ["no_docker", "info_fails"])
def test_s4_no_docker_manual_and_continues(up, tmp_path, how):
    path = _path_without(up, tmp_path, "docker") if how == "no_docker" else None
    code, out = _pty(up, ["--yes"], [("LLM_BASE_URL [", ""), ("LLM_API_KEY (секрет", ""), ("LLM_MODEL [", "")],
                     path=path, TMUX="уже внутри")
    assert code == 3, out
    report = _report(up)
    assert "руками 7.1: служба bge-m3" in report and "Docker" in report
    assert "EMBED_BASE_URL [" not in out and "EMBED_MODEL [" not in out
    assert "LLM_MODEL='t-lite:2.1'" in _env(up), "шаги после службы идут дальше"
    assert not any(c in line for line in _calls(up).splitlines() for c in ("docker pull", "docker run"))
    assert "sudo" not in _calls(up)


def test_s4_pull_retried_once_then_manual(up):
    code, out = up("--yes", DOCKER_OK="1", DOCKER_PULL_FAIL="1")
    assert code == 3, out
    assert len([line for line in _docker(up) if line.startswith("docker pull")]) == 2
    assert not [line for line in _docker(up) if line.startswith("docker run")]
    assert "руками 7.1" in _report(up)


def test_s4_critical_with_yes_not_started(up):
    code, out = up("--yes", DOCKER_OK="1", TRIVY_CRIT="2", TRIVY_HIGH="5")
    assert code == 3, out
    assert "trivy image" in _calls(up)
    assert not [line for line in _docker(up) if line.startswith("docker run")]
    report = _report(up)
    assert "руками 7.2: образ bge-m3: CRITICAL 2" in report
    assert "Запустить всё равно?" not in out


def test_s4_critical_answer_no_not_started(up):
    code, out = _pty(up, [], [("Начать?", "д"), ("Запустить всё равно? [д/Н]", "н"), ("LLM_BASE_URL [", ""),
                              ("LLM_API_KEY (секрет", ""), ("LLM_MODEL [", "")],
                     TMUX="уже внутри", DOCKER_OK="1", TRIVY_CRIT="1")
    assert code == 3, out
    assert "CRITICAL: 1" in out
    assert not [line for line in _docker(up) if line.startswith("docker run")]
    assert "руками 7.2: образ bge-m3: CRITICAL 1" in _report(up)
    assert "EMBED_BASE_URL [" not in out


def test_s4_critical_answer_yes_started_risk_in_report(up):
    code, out = _pty(up, [], [("Начать?", "д"), ("Запустить всё равно? [д/Н]", "д"), ("LLM_BASE_URL [", ""),
                              ("LLM_API_KEY (секрет", ""), ("LLM_MODEL [", ""), ("EMBED_BASE_URL [", ""),
                              ("EMBED_MODEL [", "")],
                     TMUX="уже внутри", DOCKER_OK="1", TRIVY_CRIT="1")
    assert len([line for line in _docker(up) if line.startswith("docker run")]) == 1, out
    report = _report(up)
    assert "CRITICAL 1 — запуск принят админом" in report
    assert "EMBED_BASE_URL='http://127.0.0.1:8081/v1'" in _env(up)


def test_s4_high_only_started_check_in_report(up):
    code, out = up("--yes", DOCKER_OK="1", TRIVY_HIGH="7")
    assert len([line for line in _docker(up) if line.startswith("docker run")]) == 1, out
    report = _report(up)
    checked = report.split("проверено:")[1].split("осталось руками")[0]
    assert "HIGH 7 — проверить" in checked
    assert "руками 7.2" not in report


@pytest.mark.parametrize("how", ["no_trivy", "trivy_fails"])
def test_s4_trivy_unavailable_started_manual_72(up, tmp_path, how):
    if how == "no_trivy":
        code, out = _pty(up, ["--yes"], [("LLM_BASE_URL [", ""), ("LLM_API_KEY (секрет", ""), ("LLM_MODEL [", ""),
                                         ("EMBED_BASE_URL [", ""), ("EMBED_MODEL [", "")],
                         path=_path_without(up, tmp_path, "trivy"), TMUX="уже внутри", DOCKER_OK="1")
    else:
        code, out = up("--yes", DOCKER_OK="1", TRIVY_RC="1")
    assert len([line for line in _docker(up) if line.startswith("docker run")]) == 1, out
    assert "руками 7.2: проверка образа bge-m3" in _report(up)


def test_s4_port_not_only_localhost_removed(up):
    code, out = _pty(up, ["--yes"], [("LLM_BASE_URL [", ""), ("LLM_API_KEY (секрет", ""), ("LLM_MODEL [", "")],
                     TMUX="уже внутри", DOCKER_OK="1",
                     DOCKER_PORT="80/tcp -> 0.0.0.0:8081\n80/tcp -> [::]:8081")
    assert code == 3, out
    assert "docker rm -f ruware-bge-m3" in _docker(up)
    assert "руками 7.1: служба bge-m3 открыта не только на 127.0.0.1" in _report(up)
    assert "EMBED_BASE_URL" not in _env(up)


def test_s4_health_silent_manual_embed_not_written(up):
    _conf_add(up, "TEI_WAIT_MIN=0\n")
    code, out = _pty(up, ["--yes"], [("LLM_BASE_URL [", ""), ("LLM_API_KEY (секрет", ""), ("LLM_MODEL [", "")],
                     TMUX="уже внутри", DOCKER_OK="1", TEI_SILENT="1")
    assert code == 3, out
    assert "/health" in _calls(up)
    report = _report(up)
    assert "руками 7.1: служба bge-m3 не ответила за 0 мин" in report and "docker logs ruware-bge-m3" in report
    assert "EMBED_BASE_URL [" not in out and "EMBED_BASE_URL" not in _env(up)


@pytest.mark.parametrize("state", ["exited", "created"])
def test_s4_stopped_container_started_without_pull(up, state):
    code, out = up("--yes", DOCKER_OK="1", DOCKER_STATE=state)
    docker = _docker(up)
    assert "docker start ruware-bge-m3" in docker, out
    assert not [line for line in docker if line.startswith(("docker pull", "docker run", "docker rm"))]
    assert not _trivy(up)
    assert "служба bge-m3" in _report(up).split("уже сделано:")[0]


def test_s4_port_busy_by_other(up):
    code, out = up("--yes", DOCKER_OK="1", SS_OUT="LISTEN 0 4096 127.0.0.1:8081 0.0.0.0:*")
    assert code == 3, out
    assert not [line for line in _docker(up) if line.startswith(("docker pull", "docker run"))]
    assert "руками 7.1: порт 8081 занят" in _report(up)


# --- S6, S7: update.sh цели и шаги после — таймеры по образцу ruware-hh-daily.service, TIMERS, rescore_all
SAMPLE_SERVICE = """[Unit]
Description=Рувер: сбор hh на остаток дневного лимита
After=ruware-pg.service

[Service]
Type=oneshot
WorkingDirectory=/srv/ruware/HR-agent/server
ExecStart=/bin/bash -c 'set -a; . ./.env; set +a; exec .venv/bin/python -m hr.cli run collect_hh_daily'
"""
BOTH_TIMERS = "ruware-reembed-night.timer ruware-hh-responses.timer"


def _units(up):
    return up.root.parent / "home/.config/systemd/user"


def _sample(up):
    _write(_units(up) / "ruware-hh-daily.service", SAMPLE_SERVICE)


def _from_v110(up):
    _git(up.root, "checkout", "-q", "--detach", "v1.1.0")
    _write(up.root / "server/.venvs/v1.1.0/bin/python", FAKE_PY, 0o755)
    (up.root / "server/.venv").unlink()
    (up.root / "server/.venv").symlink_to(".venvs/v1.1.0")


def _timers_full(up):
    conf = up.conf.read_text(encoding="utf-8").replace(
        'TIMERS="ruware-hh-daily.timer"', f'TIMERS="ruware-hh-daily.timer {BOTH_TIMERS}"')
    up.conf.write_text(conf, encoding="utf-8")


def _unit_keys(text, section="Timer"):
    """Ключи раздела [section] юнита: OnCalendar, Persistent, AccuracySec."""
    keys, on = {}, False
    for line in text.splitlines():
        if line.startswith("["):
            on = line == f"[{section}]"
        elif on and "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            if k in ("OnCalendar", "Persistent", "AccuracySec"):
                keys[k] = v
    return keys


def test_s6_update_fails_stops_without_timers_and_rescore(up):
    _sample(up)
    code, out = up("--yes", UPDATE_RC="1")
    assert code == 1, out
    report = _report(up)
    assert "update.sh не прошёл" in report and "причина-теста" in report
    calls = _calls(up)
    assert "update.sh v1.4.1" in calls
    assert " enable " not in calls and "daemon-reload" not in calls and "hr.cli run " not in calls
    assert not (_units(up) / "ruware-reembed-night.timer").exists()
    assert "ruware-reembed-night" not in up.conf.read_text(encoding="utf-8")
    assert not (up.backup / "update.conf.bak").exists()


def test_s7_from_v110_timers_by_sample_and_timers_line(up):
    _from_v110(up)
    _sample(up)
    conf_before = up.conf.read_text(encoding="utf-8")
    code, out = up("--yes", UPDATE_SWITCH="1")
    assert up.head() == "v1.4.1", out
    calls = _calls(up)
    assert "update.sh v1.4.1" in calls
    sample_exec = [ln for ln in SAMPLE_SERVICE.splitlines() if ln.startswith("ExecStart=")][0]
    for unit, job in (("ruware-reembed-night", "reembed_night"), ("ruware-hh-responses", "collect_hh_responses")):
        service = (_units(up) / f"{unit}.service").read_text(encoding="utf-8")
        assert sample_exec.replace("run collect_hh_daily", f"run {job}") in service.splitlines(), service
        assert "Description=Рувер: сбор hh на остаток" not in service
        assert "WorkingDirectory=/srv/ruware/HR-agent/server" in service and "Type=oneshot" in service
        assert "[Install]" in (_units(up) / f"{unit}.timer").read_text(encoding="utf-8")
        assert f"systemctl --user enable --now {unit}.timer" in calls
    assert "systemctl --user daemon-reload" in calls
    conf = up.conf.read_text(encoding="utf-8")
    assert f'TIMERS="ruware-hh-daily.timer {BOTH_TIMERS}"' in conf
    assert conf.replace(f" {BOTH_TIMERS}", "") == conf_before, "прочие строки update.conf — как были"
    assert up.conf.stat().st_mode & 0o777 == 0o600
    bak = up.backup / "update.conf.bak"
    assert bak.read_text(encoding="utf-8") == conf_before and bak.stat().st_mode & 0o777 == 0o600
    assert sorted(p.name for p in (up.root / "server").iterdir() if "update.conf" in p.name) == ["update.conf"]
    assert calls.count("hr.cli run rescore_all") == 1
    assert "hr.cli job-done rescore_all --after-crossing v1.4.0" in calls
    report = _report(up)
    done = report.split("уже сделано:")[0]
    assert "ruware-reembed-night.timer" in done and "ruware-hh-responses.timer" in done and "rescore_all" in done
    assert "руками 7.4" not in report and "руками 9.3" not in report and "руками 9.4" not in report


def test_s7_timer_lock_matches_install_autostart(up):
    """Замок: OnCalendar, Persistent, AccuracySec таймеров — как в install_autostart.sh."""
    _sample(up)
    up("--yes", UPDATE_SWITCH="1")
    autostart = (SCRIPTS / "install_autostart.sh").read_text(encoding="utf-8")
    for unit in ("ruware-reembed-night", "ruware-hh-responses"):
        m = re.search(rf'cat > "\$UNITS/{unit}\.timer" <<EOF\n(.*?)\nEOF', autostart, re.S)
        assert m, unit
        want = _unit_keys(m.group(1))
        assert want.get("OnCalendar"), unit
        assert _unit_keys((_units(up) / f"{unit}.timer").read_text(encoding="utf-8")) == want, unit


def test_s7_enabled_timer_untouched(up):
    _sample(up)
    code, out = up("--yes", UPDATE_SWITCH="1", ENABLED="ruware-reembed-night.timer")
    calls = _calls(up)
    assert not (_units(up) / "ruware-reembed-night.service").exists(), out
    assert "enable --now ruware-reembed-night.timer" not in calls
    assert "enable --now ruware-hh-responses.timer" in calls
    assert f'TIMERS="ruware-hh-daily.timer {BOTH_TIMERS}"' in up.conf.read_text(encoding="utf-8")


def test_s7_unit_exists_disabled_enable_without_rewrite(up):
    _sample(up)
    own_service = _write(_units(up) / "ruware-reembed-night.service", "# свой юнит админа\n")
    own_timer = _write(_units(up) / "ruware-reembed-night.timer", "# свой таймер админа\n")
    up("--yes", UPDATE_SWITCH="1")
    assert "systemctl --user enable --now ruware-reembed-night.timer" in _calls(up)
    assert own_service.read_text(encoding="utf-8") == "# свой юнит админа\n"
    assert own_timer.read_text(encoding="utf-8") == "# свой таймер админа\n"


def test_s7_no_sample_manual_timers_unchanged(up):
    conf_before = up.conf.read_text(encoding="utf-8")
    code, out = up("--yes", UPDATE_SWITCH="1")
    assert code == 3, out
    report = _report(up)
    assert "руками 7.4: таймер ночного пересчёта" in report and "ruware-hh-daily.service" in report
    assert "руками 7.4: таймер опроса откликов" in report
    calls = _calls(up)
    assert " enable " not in calls and "daemon-reload" not in calls
    assert not _units(up).exists() or not list(_units(up).glob("ruware-reembed-night.*"))
    assert up.conf.read_text(encoding="utf-8") == conf_before
    assert not (up.backup / "update.conf.bak").exists()


def test_s7_units_dir_not_writable_manual_report_written(up):
    """m1: нет записи в ~/.config/systemd/user — «руками 7.4», шаги и отчёт идут дальше (не обрыв set -e)."""
    _at_latest(up)
    _sample(up)
    _units(up).chmod(0o555)
    try:
        code, out = up("--yes", TEI_UP="1", JOB_DONE_RC="0")
    finally:
        _units(up).chmod(0o755)
    assert code == 3, out
    report = _report(up)
    assert re.search(r"руками 7\.4: таймер ночного пересчёта векторов \(ruware-reembed-night\.timer\): нет записи в "
                     + re.escape(str(_units(up))), report), report
    assert "руками 9.3: таймер опроса откликов hh" in report
    assert " enable " not in _calls(up) and "hr.cli job-record upgrade --stats" in _calls(up)
    assert sorted(p.name for p in _units(up).iterdir()) == ["ruware-hh-daily.service"]


def test_s7_timers_single_quoted_stays_single_quoted(up, tmp_path):
    """m2: TIMERS='…' дописывается в одинарных кавычках — $(…) в значении не исполняется при . update.conf."""
    _at_latest(up)
    pwned = tmp_path / "pwned"
    value = f"ruware-hh-daily.timer $(touch {pwned})"
    conf = up.conf.read_text(encoding="utf-8").replace('TIMERS="ruware-hh-daily.timer"', f"TIMERS='{value}'")
    up.conf.write_text(conf, encoding="utf-8")
    code, out = up("--yes", TEI_UP="1", ENABLED=BOTH_TIMERS, JOB_DONE_RC="0")
    assert f"TIMERS='{value} {BOTH_TIMERS}'" in up.conf.read_text(encoding="utf-8").splitlines(), out
    assert not pwned.exists()
    got = subprocess.run(["bash", "-c", f'. "{up.conf}"; printf %s "$TIMERS"'], capture_output=True, text=True)
    assert got.stdout == f"{value} {BOTH_TIMERS}" and not pwned.exists()


def test_s7_no_timers_line_manual(up):
    _sample(up)
    conf = up.conf.read_text(encoding="utf-8").replace('TIMERS="ruware-hh-daily.timer"\n', "")
    up.conf.write_text(conf, encoding="utf-8")
    code, out = up("--yes", UPDATE_SWITCH="1")
    assert code == 3, out
    assert "руками 7.4/9.3: таймеры в TIMERS update.conf" in _report(up)
    assert up.conf.read_text(encoding="utf-8") == conf
    assert not (up.backup / "update.conf.bak").exists()


@pytest.mark.parametrize("rc", ["0", "6", "1"])
def test_s7_rescore_all_by_job_done(up, rc):
    _at_latest(up)
    _timers_full(up)
    code, out = up("--yes", TEI_UP="1", ENABLED=BOTH_TIMERS, JOB_DONE_RC=rc)
    calls = _calls(up)
    assert "hr.cli job-done rescore_all --after-crossing v1.4.0" in calls, out
    assert calls.count("hr.cli run rescore_all") == (1 if rc == "6" else 0)
    report = _report(up)
    if rc == "0":
        assert "переоценка базы" in report.split("уже сделано:")[1].split("проверено:")[0]
    if rc == "6":
        assert "rescore_all" in report.split("уже сделано:")[0] and "изменилось 2" in report
    if rc == "1":
        assert "руками 9.4: переоценка базы" in report


def test_s7_rescore_all_busy_manual_repeat(up):
    _at_latest(up)
    _timers_full(up)
    code, out = up("--yes", TEI_UP="1", ENABLED=BOTH_TIMERS, JOB_DONE_RC="6", RUN_BUSY="1")
    assert code == 3, out
    assert _calls(up).count("hr.cli run rescore_all") == 1
    line = [ln for ln in _report(up).splitlines() if "руками 9.4" in ln]
    assert line and "уже идёт" in line[0] and "повтор" in line[0]


def test_s6_env_changed_at_latest_restarts_portal(up):
    _at_latest(up)
    _timers_full(up)
    _conf_add(up, "START_WAIT_S=2\n")
    code, out = _env_pty(up, [("LLM_MODEL [", "")], ENV_ALL_BUT["LLM_MODEL"], TEI_UP="1", ENABLED=BOTH_TIMERS,
                         JOB_DONE_RC="0", API_VERSION="v1.4.1")
    calls = _calls(up).splitlines()
    assert "update.sh v1.4.1" in calls, out
    assert calls.index("stop") > calls.index("update.sh v1.4.1") and calls.index("start") > calls.index("stop")
    assert "портал перезапущен" in _report(up)


def test_s6_latest_env_unchanged_no_restart(up):
    _at_latest(up)
    _timers_full(up)
    code, out = up("--yes", TEI_UP="1", ENABLED=BOTH_TIMERS, JOB_DONE_RC="0")
    calls = _calls(up).splitlines()
    assert "update.sh v1.4.1" not in calls and "stop" not in calls and "start" not in calls, out


def test_s6_interrupted_update_marker_runs_update(up):
    """Код уже на цели, но прерванный update.sh оставил отметку — update.sh доводит (update.sh:146-157)."""
    _at_latest(up)
    _timers_full(up)
    _write(up.root / ".releases/updating", "v1.3.0 v1.4.1\n")
    code, out = up("--yes", TEI_UP="1", ENABLED=BOTH_TIMERS, JOB_DONE_RC="0")
    assert "update.sh v1.4.1" in _calls(up), out


# --- S8, S2: проверки и отчёт — hr.cli version, hh-selftest, векторы, модель, list-timers, job-record
ALWAYS = ("руками: 7.5, 8.2, 8.4 (если был откат через v1.3.0 — funnel-carry), 9.1 (пороги комментариев), "
          "9.5 (расход hh на следующий день), 9.6 (мануалы рекрутерам)")
ALL_DONE = {"TEI_UP": "1", "ENABLED": BOTH_TIMERS, "JOB_DONE_RC": "0"}


def _all_done(up):
    _at_latest(up)
    _timers_full(up)


def test_s8_latest_all_done_checks_and_report(up):
    _all_done(up)
    code, out = up(**ALL_DONE)
    assert code == 0, out
    assert "Установлена последняя версия v1.4.1" in out
    assert _changes(up) == []
    calls = _calls(up)
    for c in ("hr.cli version", "hr.cli hh-selftest", "systemctl --user list-timers"):
        assert c in calls, c
    report = _report(up)
    checked = report.split("проверено:")[1].split("осталось руками")[0]
    assert "v1.4.1" in checked and "неприменённых" in checked
    assert "отклики hh через API открыты" in checked and "Просмотров резюме на сегодня осталось" in checked
    assert "служба векторов отвечает" in checked
    for unit in ("ruware-hh-daily.timer", *BOTH_TIMERS.split()):
        assert f"таймер {unit}" in checked
    assert ALWAYS in report.split("осталось руками")[1]
    assert re.search(r"^  руками \d", report, re.M) is None, "постоянная строка выход 3 не даёт"


def test_s8_latest_timer_not_enabled_step_runs(up):
    _all_done(up)
    _sample(up)
    code, out = up("--yes", TEI_UP="1", ENABLED="ruware-reembed-night.timer", JOB_DONE_RC="0")
    assert code == 0, out
    assert "systemctl --user enable --now ruware-hh-responses.timer" in _calls(up)
    assert "таймер ruware-hh-responses.timer" in _report(up).split("проверено:")[1]


def test_s8_wanted_timer_not_active_manual(up):
    _at_latest(up)
    code, out = up("--yes", TEI_UP="1", JOB_DONE_RC="0")
    assert code == 3, out
    report = _report(up)
    for unit in BOTH_TIMERS.split():
        assert re.search(rf"руками 7\.4/9\.3: таймер {re.escape(unit)} не запущен", report), report
    assert "руками 7.4/9.3: таймер ruware-hh-daily.timer" not in report


def test_s8_timers_line_unit_not_active_manual(up):
    _all_done(up)
    code, out = up(**ALL_DONE, LISTED="")
    assert code == 3, out
    assert "руками 7.4/9.3: таймер ruware-hh-daily.timer не запущен" in _report(up)


def test_s8_hh_responses_closed_manual_92(up):
    _all_done(up)
    code, out = up(**ALL_DONE, HH_CLOSED="1")
    assert code == 3, out
    report = _report(up)
    assert "руками 9.2: у учётки hh нет групп 1 «Работа с откликами», 3 «Резюме откликнувшихся»" in report


def test_s8_hh_selftest_fails_manual_hh_auth(up):
    _all_done(up)
    code, out = up(**ALL_DONE, HH_FAIL="1")
    assert code == 3, out
    line = [ln for ln in _report(up).splitlines() if "руками 9.2" in ln]
    assert line and "hh-auth" in line[0]


def test_s8_version_pending_manual_3(up):
    _all_done(up)
    code, out = up(**ALL_DONE, PENDING="1")
    assert code == 3, out
    assert "руками 3: hr.cli version" in _report(up)


@pytest.mark.parametrize("how", ["missing", "down"])
def test_s8_model_not_in_list_or_down_manual_75(up, how):
    _all_done(up)
    (up.root / "server/.env").write_text(ENV_FULL.replace("LLM_BASE_URL=\n", "LLM_BASE_URL='http://llm.local/v1'\n")
                                         .replace("LLM_MODEL=\n", "LLM_MODEL='t-lite:2.1'\n"), encoding="utf-8")
    env = {"LLM_MODELS": "qwen-2"} if how == "missing" else {"LLM_DOWN": "1"}
    code, out = up(**ALL_DONE, **env)
    assert code == 3, out
    assert "руками 7.5: модел" in _report(up)
    assert "curl -s" in _calls(up) and "llm.local/v1/models" in _calls(up)


def test_s8_model_ok_key_via_stdin_not_args(up):
    _all_done(up)
    (up.root / "server/.env").write_text(
        ENV_FULL.replace("LLM_BASE_URL=\n", "LLM_BASE_URL='http://llm.local/v1'\n")
        .replace("LLM_API_KEY=\n", "LLM_API_KEY='метка-секрет-ключ'\n")
        .replace("LLM_MODEL=\n", "LLM_MODEL='t-lite:2.1'\n"), encoding="utf-8")
    code, out = up(**ALL_DONE)
    assert code == 0, out
    report = _report(up)
    assert "модель" in report.split("проверено:")[1].split("осталось руками")[0]
    model_calls = [ln for ln in _calls(up).splitlines() if "/models" in ln]
    assert model_calls and all(" -K - " in ln for ln in model_calls)
    assert "метка-секрет-ключ" in (up.calls.parent / "calls.log.curlcfg").read_text(encoding="utf-8")
    for text in (out, report, _calls(up)):
        assert "метка-секрет" not in text
    assert "t-lite" not in report and "llm.local" not in report, "значения .env в отчёт не пишутся"


def test_s8_embed_base_url_empty_with_service_manual_73(up):
    _all_done(up)
    (up.root / "server/.env").write_text(
        ENV_FULL.replace("EMBED_BASE_URL='http://127.0.0.1:8081/v1'\n", "EMBED_BASE_URL=\n"), encoding="utf-8")
    code, out = up(**ALL_DONE)
    assert code == 3, out
    assert "руками 7.3: EMBED_BASE_URL пуст, а служба bge-m3 отвечает" in _report(up)


def test_s8_always_lines_in_report_with_manual(up):
    code, out = up("--yes")
    assert code == 3, out
    assert ALWAYS in _report(up) and ALWAYS in out


def test_s8_job_record_digest_revision_trivy(up):
    code, out = up("--yes", DOCKER_OK="1", TRIVY_HIGH="3")
    rec = [ln for ln in _calls(up).splitlines() if ln.startswith("hr.cli job-record upgrade --stats ")]
    assert len(rec) == 1, out
    stats = json.loads(rec[0].split(" --stats ", 1)[1])
    assert stats["tei_digest"] == _const("TEI_DIGEST") and stats["bge_revision"] == _const("BGE_REVISION")
    assert stats["trivy"] == "critical 0, high 3"
    assert stats["from"] == "v1.3.0" and stats["steps"]["tei"] == "done" and stats["steps"]["update"] == "done"
    report = _report(up)
    assert f"{TEI_IMAGE}@{_const('TEI_DIGEST')}" in report and "trivy: critical 0, high 3" in report


def test_s6_update_fails_no_checks_job_record_failed(up):
    code, out = up("--yes", UPDATE_RC="1")
    assert code == 1, out
    calls = _calls(up)
    assert "hr.cli hh-selftest" not in calls and "list-timers" not in calls
    assert "hr.cli job-record upgrade --failed" in calls


# --- T7, S3, S6, S10: сквозные — настоящий update.sh в тегах, повтор, обрыв SSH, убитый процесс; замок STEPS
REAL_DONE = {"JOB_DONE_RC": "0", "TEI_UP": "1"}


def _git_clean(up):
    return subprocess.run(["git", "status", "--porcelain"], cwd=up.root, capture_output=True, text=True).stdout


def _wait_for(cond, what, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError(f"не дождались: {what}")


def test_s3_real_update_from_v130_all_steps_then_rerun_nothing(up_real):
    """Настоящий update.sh v1.3.0 → v1.4.1: все шаги, выход 0; второй прогон — всё «уже сделано», изменений нет."""
    up = up_real
    _sample(up)
    code, out = _pty(up, ["--yes"], [("LLM_BASE_URL [", ""), ("LLM_API_KEY (секрет", "ollama"), ("LLM_MODEL [", ""),
                                     ("EMBED_BASE_URL [", ""), ("EMBED_MODEL [", ""), (CLOSE, "")],
                     DOCKER_OK="1", JOB_DONE_RC="6")
    assert code == 0, out
    assert up.head() == "v1.4.1"
    assert os.readlink(up.root / "server/.venv") == ".venvs/v1.4.1"
    assert not (up.root / ".releases/updating").exists() and not (up.root / ".releases/v1.4.1").exists()
    assert _git_clean(up) == ""
    calls = _calls(up)
    assert "hr.cli release-record --kind update --from v1.3.0 --to v1.4.1" in calls, "настоящий update.sh"
    assert calls.splitlines().count("stop") == 1 and calls.splitlines().count("start") == 1
    assert "Обновление прошло: v1.3.0 → v1.4.1" in out
    done = _report(up).split("уже сделано:")[0]
    for what in ("служба bge-m3", "строки server/.env: дописаны LLM_BASE_URL LLM_API_KEY LLM_MODEL EMBED_BASE_URL "
                 "EMBED_MODEL", "код и база: v1.3.0 → v1.4.1", "ruware-reembed-night.timer): включён",
                 "ruware-hh-responses.timer): включён", f"в TIMERS дописаны {BOTH_TIMERS}", "переоценка базы"):
        assert what in done, what
    assert (up.calls.parent / "calls.log.ran").read_text(encoding="utf-8") == "rescore_all\n"
    env_after, conf_after = _env(up), up.conf.read_text(encoding="utf-8")
    units = {p.name: p.read_text(encoding="utf-8") for p in _units(up).iterdir()}

    up.calls.unlink()
    code, out = up("--yes", JOB_DONE_RC="0")
    assert code == 0, out
    assert "Установлена последняя версия v1.4.1" in out
    calls = _calls(up)
    assert _changes(up) == [], calls
    assert "stop" not in calls.splitlines() and "start" not in calls.splitlines()
    assert "== update.sh" not in out and "hr.cli migrate" not in calls
    report = _report(up)
    assert report.split("\nсделано:\n")[1].split("\nуже сделано:")[0].strip() == "—"
    already = report.split("уже сделано:")[1].split("проверено:")[0]
    for _, _, _, what in (s.split("|") for s in _const_steps()):
        assert what in already, what
    assert _env(up) == env_after and up.conf.read_text(encoding="utf-8") == conf_after
    assert {p.name: p.read_text(encoding="utf-8") for p in _units(up).iterdir()} == units


def _const_steps():
    block = re.search(r"^STEPS=\(\n(.*?)^\)", UPGRADE_SH, re.S | re.M).group(1)
    return re.findall(r'^\s*"([^"]+)"', block, re.M)


def test_s10_hangup_during_rescore_all_goes_to_log_and_rerun_finishes(up):
    """Обрыв SSH (SIGHUP группе, терминала нет) во время rescore_all: переоценка доводится, вывод — в upgrade.log."""
    _at_latest(up)
    _timers_full(up)
    master, slave = pty.openpty()
    p = subprocess.Popen(["bash", str(SCRIPTS / "upgrade.sh"), "--yes"], cwd=up.root,
                         env=up.env_of({**ALL_DONE, "JOB_DONE_RC": "6", "RUN_SLEEP": "2", "TMUX": "уже внутри"}),
                         stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
    os.close(slave)
    fcntl.fcntl(master, fcntl.F_SETFL, fcntl.fcntl(master, fcntl.F_GETFL) | os.O_NONBLOCK)

    def running():
        try:
            os.read(master, 65536)
        except OSError:
            pass
        return "hr.cli run rescore_all" in _calls(up)

    _wait_for(running, "hr.cli run rescore_all")
    os.close(master)
    os.killpg(p.pid, signal.SIGHUP)
    assert p.wait(timeout=60) == 0
    assert (up.calls.parent / "calls.log.ran").read_text(encoding="utf-8") == "rescore_all\n", "переоценка доведена"
    log = (up.backup / "upgrade.log").read_text(encoding="utf-8")
    assert "обрыв SSH" in log
    assert "rescore_all: готово" in log and "отчёт:" in log, log
    assert "переоценка базы (rescore_all): просмотрено 5" in _report(up).split("уже сделано:")[0]

    code, out = up("--yes", **ALL_DONE)
    assert code == 0, out
    assert _calls(up).count("hr.cli run rescore_all") == 1
    assert "переоценка базы" in _report(up).split("уже сделано:")[1].split("проверено:")[0]


def test_s10_killed_during_update_sh_rerun_finishes(up_real):
    """Процесс убит во время миграции update.sh: код уже на цели, отметка .releases/updating — повтор доводит."""
    up = up_real
    _sample(up)
    (up.root / "server/.env").write_text(ENV_FULL, encoding="utf-8")
    p = subprocess.Popen(["bash", str(SCRIPTS / "upgrade.sh"), "--yes"], cwd=up.root,
                         env=up.env_of({"TEI_UP": "1", "MIGRATE_SLEEP": "30"}), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    _wait_for(lambda: "hr.cli migrate\n" in _calls(up), "миграция update.sh")
    os.killpg(p.pid, signal.SIGKILL)
    p.wait(timeout=30)
    assert up.head() == "v1.4.1" and (up.root / ".releases/updating").exists()
    assert "start" not in _calls(up).splitlines(), "портал остановлен, запуск не дошёл"

    code, out = up("--yes", TEI_UP="1", JOB_DONE_RC="6")
    assert code == 0, out
    assert "доведено" in out
    assert os.readlink(up.root / "server/.venv") == ".venvs/v1.4.1"
    assert not (up.root / ".releases/updating").exists()
    calls = _calls(up)
    assert "hr.cli release-record --kind update --from v1.3.0 --to v1.4.1" in calls
    assert calls.splitlines()[-1] != "stop" and calls.splitlines().count("start") == 1
    assert calls.count("hr.cli run rescore_all") == 1
    done = _report(up).split("уже сделано:")[0]
    assert "код и база: установка v1.4.1 доведена (update.sh)" in done and "v1.4.1 → v1.4.1" not in done
    assert "ruware-hh-responses.timer): включён" in done


def test_s10_hangup_during_update_sh_without_tmux_cancels_rerun_finishes(up_real):
    """m3: обрыв SSH (SIGHUP группе) во время update.sh без tmux — обновление отменено, прежняя версия, выход 1,
    отчёт с причиной; повторный запуск доводит. Раздел 0.8 ОБНОВЛЕНИЕ_портала.md говорит так же."""
    up = up_real
    _sample(up)
    (up.root / "server/.env").write_text(ENV_FULL, encoding="utf-8")
    p = subprocess.Popen(["bash", str(SCRIPTS / "upgrade.sh"), "--yes"], cwd=up.root,
                         env=up.env_of({"TEI_UP": "1", "MIGRATE_SLEEP": "30"}), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    _wait_for(lambda: "hr.cli migrate\n" in _calls(up), "миграция update.sh")
    os.killpg(p.pid, signal.SIGHUP)
    assert p.wait(timeout=60) == 1
    assert up.head() == "v1.3.0" and os.readlink(up.root / "server/.venv") == ".venvs/v1.3.0"
    report = _report(up)
    assert "руками 3: update.sh не прошёл (выход 1): обрыв SSH — обновление отменено" in report, report
    assert str(up.backup / "update.log") in report
    assert "hr.cli run " not in _calls(up) and not (_units(up) / "ruware-reembed-night.timer").exists()
    assert "обрыв SSH" in (up.backup / "upgrade.log").read_text(encoding="utf-8")

    code, out = up("--yes", TEI_UP="1", JOB_DONE_RC="6")
    assert code == 0, out
    assert up.head() == "v1.4.1" and "код и база: v1.3.0 → v1.4.1" in _report(up)

    manual = (SCRIPTS.parents[1] / "ОБНОВЛЕНИЕ_портала.md").read_text(encoding="utf-8")
    s08 = " ".join(manual.split("### 0.8.", 1)[1].split("### 0.9.", 1)[0].split())
    assert "обрыв отменяет обновление" in s08 and "кодом 1" in s08 and "запустите `upgrade.sh` ещё раз" in s08, s08
    assert "Без tmux** — скрипт тоже доводит работу" not in s08


def _changelog_manual():
    """Версии CHANGELOG.md после v1.1.0 с непустыми «Ручными шагами» (не «Нет.»)."""
    text = (SCRIPTS.parents[1] / "CHANGELOG.md").read_text(encoding="utf-8")
    out = []
    for m in re.finditer(r"^## (v\d+\.\d+\.\d+) — .*?(?=^## |\Z)", text, re.S | re.M):
        ver = m.group(1)
        if tuple(map(int, ver[1:].split("."))) <= (1, 1, 0):
            continue
        steps = re.search(r"^### Ручные шаги\n(.*?)(?=^### |\Z)", m.group(0), re.S | re.M)
        body = steps.group(1).strip() if steps else ""
        if body and body.rstrip(".").lower() not in ("нет", "—"):
            out.append(ver)
    return out


def test_s3_lock_steps_cover_changelog_manual_steps():
    """Замок: у каждой версии после v1.1.0 с «Ручными шагами» — строка STEPS «с версии» или «# руками vX.Y.Z: …»."""
    versions = _changelog_manual()
    assert {"v1.2.0", "v1.3.0", "v1.4.0"} <= set(versions), versions
    froms = {s.split("|")[1] for s in _const_steps()}
    for ver in versions:
        marked = re.search(rf"^# руками {re.escape(ver)}: \S", UPGRADE_SH, re.M)
        assert ver in froms or marked, f"{ver}: «Ручные шаги» в CHANGELOG.md, а в upgrade.sh нет шага или пометки"

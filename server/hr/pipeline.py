"""Конвейер: наблюдение → версия и дифф → события → порог → сшивка → балл → сигналы.

Узлы 1–5 раздела 3.2 архитектуры. Функции работают внутри переданной транзакции:
одно резюме применяется целиком или никак. Модель здесь не вызывается (решение
спеки «модель вне транзакции»): объяснения досчитывает explain после фиксации.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg

from . import alerts, embed, scoring
from .db import ConnFactory, j, one, rows, run, setting, val
from .jobs import JobStats
from .names import name_variants
from .normalize import Norm, label_of, normalize

# Поля наблюдения, которые сравниваются между версиями
TRACKED = ("title", "city", "employer_current", "employers", "skills", "exp_years", "avg_tenure_months",
           "salary_expect", "relocation_ready", "open_for_search", "updated_at_src")


@dataclass
class ObsResult:
    id: int
    new: bool
    changed: bool
    person_id: int | None
    was_gone: bool = False
    diff: dict = field(default_factory=dict)


def _fields(n: Norm) -> dict:
    return {k: getattr(n, k) for k in TRACKED} | {"url": n.url}


def _aware(d: datetime) -> datetime:
    """Дата без пояса из файла выгрузки считается UTC, как её сохранит timestamptz."""
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _same(a, b) -> bool:
    if isinstance(a, datetime) and isinstance(b, datetime):
        return _aware(a) == _aware(b)
    if a is not None and b is not None and isinstance(b, float):
        return abs(float(a) - b) < 0.05
    if a in (None, "", []) and b in (None, "", []):
        return True
    return a == b


def _plain(v):
    """Значение для jsonb: даты строкой, numeric из базы — числом."""
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def diff_of(old: dict, n: Norm) -> dict:
    out: dict = {}
    for k in TRACKED:
        a, b = old.get(k), getattr(n, k)
        if k in ("employers", "skills"):
            sa, sb = set(a or []), set(b or [])
            if sa != sb:
                out[k] = {"added": sorted(sb - sa), "removed": sorted(sa - sb)}
        elif not _same(a, b):
            out[k] = {"from": _plain(a), "to": _plain(b)}
    return out


def events_from_diff(diff: dict, keywords: set[str]) -> list[tuple[str, dict]]:
    """Дифф версии → события obs_event (S10). resume_updated — только если других нет."""
    ev: list[tuple[str, dict]] = []
    if diff.get("employer_current", {}).get("to"):
        ev.append(("employer_changed", diff["employer_current"]))
    if "salary_expect" in diff:
        ev.append(("salary_changed", diff["salary_expect"]))
    if diff.get("open_for_search", {}).get("to") is True:
        ev.append(("opened_for_search", {}))
    added = diff.get("skills", {}).get("added", [])
    kw = {k.lower() for k in keywords}
    hit = [s for s in added if s.lower() in kw or any(len(k) > 3 and k in s.lower() for k in kw)]
    if hit:
        ev.append(("skill_added", {"skills": hit}))
    if "city" in diff or diff.get("relocation_ready", {}).get("to") is True:
        ev.append(("geo_changed", {k: diff[k] for k in ("city", "relocation_ready") if k in diff}))
    if not ev and diff:
        ev.append(("resume_updated", {"fields": sorted(diff)}))
    return ev


def upsert_observation(conn: psycopg.Connection, source: dict, n: Norm, raw: dict, now: datetime) -> ObsResult:
    """Записывает резюме. Неизменное — только last_seen; изменившееся — новая версия с диффом."""
    keep = (now + timedelta(days=30 * int(setting(conn, "retention_observation_months", 12)))).date()
    h = n.content_hash()
    old = one(conn, "SELECT * FROM observation WHERE source_id = %s AND external_id = %s FOR UPDATE",
              (source["id"], n.external_id))
    f = _fields(n) | {"raw": j(raw), "hash": h, "keep": keep, "now": now}
    if old is None:
        oid = val(conn, """
            INSERT INTO observation (source_id, external_id, url, title, city, employer_current, employers, skills,
                exp_years, avg_tenure_months, salary_expect, relocation_ready, open_for_search, updated_at_src,
                raw, content_hash, retention_until, first_seen, last_seen)
            VALUES (%(sid)s, %(ext)s, %(url)s, %(title)s, %(city)s, %(employer_current)s, %(employers)s, %(skills)s,
                %(exp_years)s, %(avg_tenure_months)s, %(salary_expect)s, %(relocation_ready)s, %(open_for_search)s,
                %(updated_at_src)s, %(raw)s, %(hash)s, %(keep)s, %(now)s, %(now)s)
            RETURNING id""", f | {"sid": source["id"], "ext": n.external_id})
        run(conn, "INSERT INTO obs_version (observation_id, content_hash, raw, captured_at) VALUES (%s, %s, %s, %s)",
            (oid, h, j(raw), now))
        return ObsResult(oid, True, False, None)
    if old["content_hash"] == h:
        run(conn, "UPDATE observation SET last_seen = %s, is_gone = false, retention_until = %s WHERE id = %s",
            (now, keep, old["id"]))
        return ObsResult(old["id"], False, False, old["person_id"], old["is_gone"])
    diff = diff_of(old, n)
    run(conn, """
        UPDATE observation SET url = %(url)s, title = %(title)s, city = %(city)s,
            employer_current = %(employer_current)s, employers = %(employers)s, skills = %(skills)s,
            exp_years = %(exp_years)s, avg_tenure_months = %(avg_tenure_months)s, salary_expect = %(salary_expect)s,
            relocation_ready = %(relocation_ready)s, open_for_search = %(open_for_search)s,
            updated_at_src = %(updated_at_src)s, raw = %(raw)s, content_hash = %(hash)s,
            last_seen = %(now)s, is_gone = false, retention_until = %(keep)s
        WHERE id = %(id)s""", f | {"id": old["id"]})
    run(conn, """INSERT INTO obs_version (observation_id, content_hash, raw, diff, captured_at)
                 VALUES (%s, %s, %s, %s, %s)""", (old["id"], h, j(raw), j(diff), now))
    return ObsResult(old["id"], False, bool(diff), old["person_id"], old["is_gone"], diff)


# ------------------------------------------------------------------ профили и человек

def with_synonyms(conn: psycopg.Connection, profiles: list[dict]) -> list[dict]:
    """Добавляет к строкам профилей синонимы ключей (S5): {нормализованный ключ: [термины]}."""
    syn: dict[str, dict[str, list[str]]] = {}
    for r in rows(conn, """SELECT role_code, keyword, synonyms FROM role_synonym
                           WHERE role_code = ANY(%s) AND cardinality(synonyms) > 0""",
                  ([p["code"] for p in profiles],)):
        syn.setdefault(r["role_code"], {})[r["keyword"]] = list(r["synonyms"])
    for p in profiles:
        p["synonyms"] = syn.get(p["code"], {})
    return profiles


def current_profiles(conn: psycopg.Connection, collecting: bool = False) -> list[dict]:
    """Действующая версия по каждому коду: активна, утверждена, утверждена последней (S17).
    collecting — только те, по которым ищем людей: без должностей на паузе (hh-integration S9) — для обхода
    и порога заведения; оценки уже заведённых считаются по всем."""
    out = with_synonyms(conn, rows(conn, """
        SELECT DISTINCT ON (rp.code) rp.*, d.code AS dept_code
        FROM role_profile rp JOIN department d ON d.id = rp.department_id
        WHERE rp.is_active AND rp.approved_by IS NOT NULL AND rp.approved_at IS NOT NULL
        ORDER BY rp.code, rp.approved_at DESC, rp.id DESC"""))
    if not collecting:
        return out
    paused = paused_codes(conn)                          # один запрос на список, не на каждый профиль
    return [p for p in out if p["code"] not in paused]


def paused_codes(conn: psycopg.Connection) -> set[str]:
    from . import profiles  # profiles импортирует pipeline — импорт здесь, без цикла
    return profiles.paused_codes(conn)


def keyword_terms(profiles: list[dict]) -> set[str]:
    """Ключи профилей и их синонимы — для события «новый навык» (S5)."""
    out: set[str] = set()
    for pr in profiles:
        syn = pr.get("synonyms") or {}
        for k in pr.get("keywords") or []:
            out.add(k)
            out.update(syn.get(scoring.norm_keyword(k), []))
    return out


def params(conn: psycopg.Connection) -> scoring.Params:
    return scoring.Params.load(lambda k, d: setting(conn, k, d))


def norm_person(n: Norm) -> scoring.Person:
    return scoring.Person(title=n.title, city=n.city, employers=n.employers, positions=n.positions,
                          skills=n.skills, exp_years=n.exp_years, avg_tenure_months=n.avg_tenure_months,
                          salary_expect=n.salary_expect, relocation_ready=n.relocation_ready,
                          text=" ".join(filter(None, [n.about, n.education])))


def person_data(conn: psycopg.Connection, person_id: int) -> scoring.Person:
    """Все наблюдения человека: свежее резюме главное, навыки и места работы объединяются.
    Должности из опыта и текст — из разбора сырого ответа (normalize): в колонках observation их нет,
    а балл обязан совпадать с баллом при входе (norm_person) — AD-2."""
    obs = rows(conn, """SELECT o.*, s.code AS source_code FROM observation o JOIN source s ON s.id = o.source_id
                        WHERE o.person_id = %s
                        ORDER BY o.is_gone, coalesce(o.updated_at_src, o.last_seen) DESC""", (person_id,))
    p = scoring.Person()
    if not obs:
        return p
    main = obs[0]
    p.title, p.city, p.salary_expect = main["title"], main["city"], main["salary_expect"]
    p.relocation_ready, p.avg_tenure_months = main["relocation_ready"], main["avg_tenure_months"]
    p.exp_years = max((float(o["exp_years"]) for o in obs if o["exp_years"] is not None), default=None)
    texts = []
    for o in obs:
        p.employers += [e for e in o["employers"] if e not in p.employers]
        p.skills += [s for s in o["skills"] if s.lower() not in {x.lower() for x in p.skills}]
        n = norm_person(normalize(o["source_code"], o["raw"]))
        if o is main:
            p.positions = list(n.positions)      # как при входе: должности опыта главного резюме
        else:
            p.positions += [t for t in [o["title"], *n.positions] if t and t != p.title and t not in p.positions]
        texts.append(n.text)
    p.text = " ".join(filter(None, texts))
    p.open_code = bool(one(conn, """SELECT 1 FROM social_profile WHERE person_id = %s
                                    AND kind IN ('github', 'gitlab') AND confidence = 'confirmed'""", (person_id,)))
    return p


@dataclass
class Semantic:
    """Косинус векторов резюме и версий профиля для признака semantic (S7, S8).
    on=False — способ hash-v1: хеш-векторы смысла не несут, признака нет."""
    on: bool = False
    sims: dict[int, float] = field(default_factory=dict)
    skip: str | None = None
    no_profile_vec: set[int] = field(default_factory=set)   # версии профиля без вектора текущего способа

    @classmethod
    def of(cls, conn: psycopg.Connection, profile_ids: list[int], *, person_id: int | None = None,
           vec: list[float] | None = None) -> Semantic:
        """Один запрос: ops.profile_embedding × вектор человека (person_embedding) или готовый vec
        текущего способа. Нет вектора — пометка embed_down (служба недоступна), иначе no_profile_vector
        (нет у версии профиля) или no_vector (нет у резюме)."""
        model = embed.method()
        if model == embed.HASH:
            return cls()
        if vec is not None:
            found = rows(conn, """SELECT role_profile_id, 1 - (embedding <=> %s::vector) AS cos
                                  FROM ops.profile_embedding WHERE role_profile_id = ANY(%s) AND embed_model = %s""",
                         (embed.literal(vec), profile_ids, model))
        elif person_id is not None:
            found = rows(conn, """SELECT pe.role_profile_id, 1 - (pe.embedding <=> e.embedding) AS cos
                                  FROM ops.profile_embedding pe
                                  JOIN person_embedding e ON e.person_id = %s AND e.embed_model = pe.embed_model
                                  WHERE pe.role_profile_id = ANY(%s) AND pe.embed_model = %s""",
                         (person_id, profile_ids, model))
        else:
            found = []
        sims = {r["role_profile_id"]: float(r["cos"]) for r in found}
        if len(sims) == len(set(profile_ids)):
            return cls(True, sims)
        if embed.down_since(conn):
            return cls(True, sims, "embed_down")
        resume_vec = vec is not None or (person_id is not None and one(
            conn, "SELECT 1 FROM person_embedding WHERE person_id = %s AND embed_model = %s",
            (person_id, model)) is not None)
        if not resume_vec:
            return cls(True, sims, "no_vector")
        have = {r["role_profile_id"] for r in rows(conn, """SELECT role_profile_id FROM ops.profile_embedding
                                                         WHERE role_profile_id = ANY(%s) AND embed_model = %s""",
                                                      (profile_ids, model))}
        return cls(True, sims, "no_vector", set(profile_ids) - have)

    def kw(self, profile_id: int) -> dict:
        """Аргументы scoring.score для версии профиля."""
        if not self.on:
            return {}
        if profile_id in self.sims:
            return {"semantic": self.sims[profile_id]}
        if profile_id in self.no_profile_vec:   # вектор резюме есть, нет у профиля
            return {"semantic_skip": "no_profile_vector"}
        return {"semantic_skip": self.skip}


def rescore_person(conn: psycopg.Connection, person_id: int, profiles: list[dict] | None = None) -> list[dict]:
    """Пересчёт match по действующим профилям. Разбор — по шаблону; модель досчитает его позже (explain)."""
    profiles = current_profiles(conn) if profiles is None else profiles
    person, prm = person_data(conn, person_id), params(conn)
    sem = Semantic.of(conn, [pr["id"] for pr in profiles], person_id=person_id)
    out = []
    for pr in profiles:
        s = scoring.score(person, scoring.Profile.from_row(pr), prm, **sem.kw(pr["id"]))
        prev = one(conn, """SELECT score, profile_version, features ? '_no_core' AS no_core FROM match
                            WHERE person_id = %s AND role_profile_id = %s""", (person_id, pr["id"]))
        t = scoring.template_explanation(s)
        text = "\n".join([t["why"], t["gap"], "Спросить: " + "; ".join(t["questions"])])
        unchanged = (prev and prev["score"] == s.score and prev["profile_version"] == pr["version"]
                     and prev["no_core"] == ("_no_core" in s.features))
        if not unchanged:
            run(conn, """
                INSERT INTO match (person_id, role_profile_id, profile_version, score, features, explanation, model)
                VALUES (%s, %s, %s, %s, %s, %s, 'template')
                ON CONFLICT (person_id, role_profile_id) DO UPDATE SET profile_version = EXCLUDED.profile_version,
                    score = EXCLUDED.score, features = EXCLUDED.features, explanation = EXCLUDED.explanation,
                    model = 'template', scored_at = now()""",
                (person_id, pr["id"], pr["version"], s.score, j(s.features), text))
        out.append({"profile": pr, "score": s.score, "prev": prev["score"] if prev else None, "s": s})
    from . import tweaks  # tweaks считает «мой балл» через этот модуль — импорт здесь, без цикла
    tweaks.rescore_person_all(conn, person_id)
    return out


def person_text(p: scoring.Person) -> str:
    return " ".join(filter(None, [p.title, p.city, " ".join(p.positions), " ".join(p.skills),
                                  " ".join(p.employers), p.text[:4000]]))


def write_embedding(conn: psycopg.Connection, person_id: int, vec: list[float], model: str, now: datetime) -> None:
    run(conn, """INSERT INTO person_embedding (person_id, embedding, embed_model, updated_at)
                 VALUES (%s, %s::vector, %s, %s)
                 ON CONFLICT (person_id) DO UPDATE SET embedding = EXCLUDED.embedding,
                     embed_model = EXCLUDED.embed_model, updated_at = EXCLUDED.updated_at""",
        (person_id, embed.literal(vec), model, now))


def add_event(conn: psycopg.Connection, obs_id: int, person_id: int | None, kind: str, detail: dict,
              now: datetime) -> int:
    eid = val(conn, """INSERT INTO obs_event (observation_id, person_id, kind, detail, happened_at)
                       VALUES (%s, %s, %s, %s, %s) RETURNING id""", (obs_id, person_id, kind, j(detail), now))
    if person_id:
        run(conn, "UPDATE person SET last_event_at = %s WHERE id = %s", (now, person_id))
    return eid


def create_person(conn: psycopg.Connection, n: Norm, now: datetime) -> int:
    return val(conn, """INSERT INTO person (label, city, name_variants, nicknames, created_at, last_event_at)
                        VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
               (label_of(n), n.city, name_variants(n.name), [x.lower() for x in n.nicknames], now, now))


# ------------------------------------------------------------------ сшивка

def stitch_candidates(conn: psycopg.Connection, n: Norm, exclude_obs: int) -> list[tuple[int, float, dict]]:
    """Похожие люди с других наблюдений: ник — сразу 1,0; иначе взвешенное сходство (S14, S15)."""
    nicks = [x.lower() for x in n.nicknames]
    cands = rows(conn, """
        SELECT p.id, p.nicknames, o.title, o.city, o.employers, o.exp_years
        FROM person p JOIN observation o ON o.person_id = p.id
        WHERE o.id <> %(obs)s AND p.watch <> 'dropped'
          AND (o.employers && %(emp)s::text[] OR similarity(p.label, %(label)s) > 0.45
               OR p.nicknames && %(nicks)s::text[])
        LIMIT 100""", {"obs": exclude_obs, "emp": n.employers, "label": label_of(n), "nicks": nicks})
    best: dict[int, tuple[float, dict]] = {}
    for c in cands:
        if nicks and set(nicks) & set(c["nicknames"]):
            sim, ev = 1.0, {"nick": sorted(set(nicks) & set(c["nicknames"]))}
        else:
            ea, eb = {e.lower() for e in n.employers}, {e.lower() for e in c["employers"]}
            emp = len(ea & eb) / len(ea | eb) if ea and eb else 0.0
            title = scoring.trigram_sim(n.title, c["title"])
            city = 1.0 if n.city and c["city"] and n.city.lower() == c["city"].lower() else 0.0
            exp = 1.0 if (n.exp_years is not None and c["exp_years"] is not None
                          and abs(n.exp_years - float(c["exp_years"])) <= 1) else 0.0
            sim = round(0.5 * emp + 0.25 * title + 0.15 * city + 0.1 * exp, 3)
            ev = {"employers": sorted(ea & eb), "title_sim": round(title, 2), "city": bool(city),
                  "exp_close": bool(exp)}
        if sim > best.get(c["id"], (-1.0, {}))[0]:
            best[c["id"]] = (sim, ev)
    return sorted(((pid, s, e) for pid, (s, e) in best.items()), key=lambda x: -x[1])


def attach(conn: psycopg.Connection, person_id: int, obs_id: int, n: Norm) -> None:
    run(conn, "SELECT id FROM person WHERE id = %s FOR UPDATE", (person_id,))
    run(conn, "UPDATE observation SET person_id = %s WHERE id = %s", (person_id, obs_id))
    run(conn, """UPDATE person SET
                   name_variants = ARRAY(SELECT DISTINCT unnest(name_variants || %s::text[])),
                   nicknames = ARRAY(SELECT DISTINCT unnest(nicknames || %s::text[]))
                 WHERE id = %s""", (name_variants(n.name), [x.lower() for x in n.nicknames], person_id))


def ask_merge(conn: psycopg.Connection, new_id: int, other: int, sim: float, ev: dict) -> None:
    """Спорная сшивка не склеивается молча: вопрос рекрутеру в очередь действий."""
    a, b = sorted((new_id, other))
    mid = val(conn, """INSERT INTO person_merge_candidate (person_a, person_b, similarity, evidence)
                       VALUES (%s, %s, %s, %s) RETURNING id""", (a, b, sim, j(ev)))
    run(conn, "INSERT INTO action_queue (kind, person_id, payload) VALUES ('merge_persons', %s, %s)",
        (new_id, j({"merge_candidate_id": mid, "person_a": a, "person_b": b, "similarity": sim, "evidence": ev})))


# ------------------------------------------------------------------ шаг конвейера

@dataclass
class ProcessResult:
    observation_id: int
    new: bool
    changed: bool
    person_id: int | None = None
    person_created: bool = False
    events: list[tuple[str, dict]] = field(default_factory=list)
    merge_question: bool = False
    alerts: int = 0
    scores: list[dict] = field(default_factory=list)


def passes_threshold(conn: psycopg.Connection, n: Norm, profiles: list[dict], partial: bool = False,
                     vec: list[float] | None = None) -> int | None:
    """Лучший балл резюме, если он не ниже watch_threshold; иначе None (S12, S13).
    partial — выдача поиска без навыков: решаем, запрашивать ли полное резюме.
    vec — вектор полного резюме из «серой зоны» (S7): балл с близостью по смыслу."""
    best = best_score(conn, n, profiles, partial, vec)
    return best if best >= int(setting(conn, "watch_threshold", 60)) else None


def best_score(conn: psycopg.Connection, n: Norm, profiles: list[dict], partial: bool = False,
               vec: list[float] | None = None) -> int:
    """Лучший балл резюме по профилям, без порога."""
    prm = params(conn)
    sem = Semantic.of(conn, [pr["id"] for pr in profiles], vec=vec) if vec is not None and not partial \
        else Semantic()
    return max((scoring.score(norm_person(n), scoring.Profile.from_row(pr), prm, partial=partial,
                              **sem.kw(pr["id"])).score for pr in profiles), default=0)


def gray_zone(conn: psycopg.Connection, n: Norm, profiles: list[dict]) -> bool:
    """Полное резюме, которому близость по смыслу может дать порог (S7): балл при полном смысле
    не ниже watch_threshold. Только тогда вектор считается до транзакции; при hash-v1 — никогда."""
    if embed.method() == embed.HASH or not profiles:
        return False
    prm, person = params(conn), norm_person(n)
    thr = int(setting(conn, "watch_threshold", 60))
    return any(scoring.score(person, scoring.Profile.from_row(pr), prm, semantic=1.0).score >= thr
               for pr in profiles)


def card_for_observation(conn: psycopg.Connection, res: ProcessResult, source_code: str, n: Norm,
                         now: datetime, profiles: list[dict], vec: list[float] | None = None) -> bool:
    """Наблюдение без карточки: порог → сшивка → своя карточка или привязка. False — ниже порога."""
    best = passes_threshold(conn, n, profiles, vec=vec) if profiles else None
    if best is None:
        return False
    _stitch_or_create(conn, res, source_code, n, now, best)
    return True


def forced_card(conn: psycopg.Connection, res: ProcessResult, source_code: str, n: Norm, raw: dict,
                now: datetime, profiles: list[dict], vec: list[float] | None = None) -> None:
    """Наблюдение, которое обязано получить карточку (отклик hh): без порога. Тот же соискатель hh (owner.id) —
    его человек; иначе обычная сшивка; иначе новая карточка."""
    o = raw.get("owner")
    owner = o.get("id") if isinstance(o, dict) else None
    pid = val(conn, """SELECT person_id FROM observation
                       WHERE (raw->'owner'->>'id') = %s AND person_id IS NOT NULL AND id <> %s
                       ORDER BY last_seen DESC LIMIT 1""", (str(owner), res.observation_id)) if owner else None
    if pid:
        res.person_id = pid
        attach(conn, pid, res.observation_id, n)
        res.events = [("resume_updated", {"new_source": source_code, "same_owner": True})]
        return
    _stitch_or_create(conn, res, source_code, n, now, best_score(conn, n, profiles, vec=vec) if profiles else 0)


def _stitch_or_create(conn: psycopg.Connection, res: ProcessResult, source_code: str, n: Norm, now: datetime,
                      best: int) -> None:
    cands = stitch_candidates(conn, n, res.observation_id)
    auto = float(setting(conn, "merge_auto_similarity", 0.92))
    ask = float(setting(conn, "merge_ask_similarity", 0.6))
    if cands and cands[0][1] >= auto:
        res.person_id = cands[0][0]
        attach(conn, res.person_id, res.observation_id, n)
        res.events = [("resume_updated", {"new_source": source_code, "similarity": cands[0][1]})]
        return
    res.person_id = create_person(conn, n, now)
    res.person_created = True
    run(conn, "UPDATE observation SET person_id = %s WHERE id = %s", (res.person_id, res.observation_id))
    res.events = [("new", {"source": source_code, "score": best})]
    if cands and cands[0][1] >= ask:
        ask_merge(conn, res.person_id, *cands[0])
        res.merge_question = True


def _finish(conn: psycopg.Connection, res: ProcessResult, now: datetime, profiles: list[dict],
            vec: list[float] | None = None) -> ProcessResult:
    for kind, detail in res.events:
        add_event(conn, res.observation_id, res.person_id, kind, detail, now)
    model = embed.method()
    if vec is not None and model != embed.HASH and (res.person_created or not one(
            conn, "SELECT 1 FROM person_embedding WHERE person_id = %s AND embed_model = %s",
            (res.person_id, model))):
        # вектор «серой зоны» посчитан до транзакции; у сшитого с вектором человека его досчитает ночь
        write_embedding(conn, res.person_id, vec, model, now)
    res.scores = rescore_person(conn, res.person_id, profiles)
    if embed.method() == embed.HASH:
        # вектор в коде считается сразу; у провайдера — задачей score, вне транзакции
        write_embedding(conn, res.person_id, embed.hash_vector(person_text(person_data(conn, res.person_id))),
                        embed.HASH, now)
    res.alerts = alerts.evaluate(conn, res.person_id, res.events, res.scores, now)
    run(conn, "UPDATE obs_event SET processed = true WHERE observation_id = %s AND NOT processed",
        (res.observation_id,))
    return res


def _collecting(conn: psycopg.Connection, profiles: list[dict]) -> list[dict]:
    """Порог заведения — без должностей на паузе (hh-integration S9)."""
    stopped = paused_codes(conn)
    return [p for p in profiles if p["code"] not in stopped]


def process(conn: psycopg.Connection, source: dict, n: Norm, raw: dict, now: datetime,
            vec: list[float] | None = None, force: bool = False) -> ProcessResult:
    """Приём одного резюме: от записи до оценок. Вызывается внутри транзакции резюме.
    vec — вектор полного резюме hh из «серой зоны», посчитанный до транзакции (S7).
    force — человек нужен при любом балле (отклик hh, hh-integration S2): res.person_id всегда есть."""
    obs = upsert_observation(conn, source, n, raw, now)
    res = ProcessResult(obs.id, obs.new, obs.changed, obs.person_id)
    if not (obs.new or obs.changed or obs.was_gone or (force and obs.person_id is None)):
        return res
    profiles = current_profiles(conn)
    if obs.person_id is None:
        if force:
            forced_card(conn, res, source["code"], n, raw, now, profiles, vec)
        elif not card_for_observation(conn, res, source["code"], n, now, _collecting(conn, profiles), vec):
            return res              # «увидел, но мимо»: наблюдение лежит до следующего изменения
    else:
        res.events = (events_from_diff(obs.diff, keyword_terms(profiles)) if obs.changed
                      else [("resume_updated", {"reappeared": True})])
        run(conn, "UPDATE person SET label = %s, city = coalesce(%s, city) WHERE id = %s",
            (label_of(n), n.city, res.person_id))
    return _finish(conn, res, now, profiles, vec)


# ------------------------------------------------------------------ переоценка по новой версии

class ProfileNotApproved(ValueError):
    pass


BATCH = 200


def rescore_profile(conn_factory: ConnFactory, role_profile_id: int, now: datetime | None = None) -> JobStats:
    """Переоценка по утверждённой версии: все люди, включая «не наш» и кандидатов, и наблюдения
    без карточки в пределах срока хранения (S20). Пачками, каждая в своей транзакции."""
    now = now or datetime.now(UTC)
    stats = JobStats()
    with conn_factory() as conn:
        pr = one(conn, """SELECT rp.*, d.code AS dept_code FROM role_profile rp
                          JOIN department d ON d.id = rp.department_id WHERE rp.id = %s""", (role_profile_id,))
        if not pr or pr["approved_by"] is None or pr["approved_at"] is None:
            raise ProfileNotApproved(f"версия профиля {role_profile_id} не утверждена")
        with_synonyms(conn, [pr])
    last = 0
    while True:
        with conn_factory() as conn:
            ids = [r["id"] for r in rows(conn, "SELECT id FROM person WHERE id > %s ORDER BY id LIMIT %s",
                                         (last, BATCH))]
            for pid in ids:
                rescore_person(conn, pid, [pr])
        if not ids:
            break
        stats.seen += len(ids)
        last = ids[-1]
    last = 0
    while True:
        with conn_factory() as conn:
            obs = rows(conn, """SELECT o.id, o.raw, s.code FROM observation o JOIN source s ON s.id = o.source_id
                                WHERE o.person_id IS NULL AND o.id > %s AND NOT o.is_gone
                                  AND (o.retention_until IS NULL OR o.retention_until >= %s::date)
                                ORDER BY o.id LIMIT %s""", (last, now, BATCH))
            profiles = current_profiles(conn)
            collecting = _collecting(conn, profiles)       # hh-integration S9: порог — без должностей на паузе
            for o in obs:
                res = ProcessResult(o["id"], False, False)
                if card_for_observation(conn, res, o["code"], normalize(o["code"], o["raw"]), now, collecting):
                    _finish(conn, res, now, profiles)
                    stats.persons += int(res.person_created)
        if not obs:
            break
        stats.skipped += len(obs)
        last = obs[-1]["id"]
    with conn_factory() as conn:                      # ревью m4: как в rescore_all, по коду этой должности
        stats.extra = {"dismissed": len(dismiss_no_core(conn, now, pr["code"]))}
    return stats


def dismiss_no_core(conn: psycopg.Connection, now: datetime, code: str | None = None) -> list[int]:
    """hh-integration S10: открытые сигналы, чья должность по действующей версии профиля не засчитана
    (_no_core), — dismissed от служебного агента. code — только эта должность; None — все. Возвращает id."""
    from .hh_responses import agent_id  # hh_responses импортирует pipeline — импорт здесь, без цикла
    return [r["id"] for r in rows(conn, """
        UPDATE alert a SET state = 'dismissed', decided_at = %s, decided_by = %s
        FROM role_profile rp
        WHERE a.state = 'new' AND rp.id = a.role_profile_id AND (%s::text IS NULL OR rp.code = %s)
          AND EXISTS (
            SELECT 1 FROM match m JOIN role_profile x ON x.id = m.role_profile_id
            WHERE m.person_id = a.person_id AND x.code = rp.code AND m.features ? '_no_core'
              AND x.id IN (SELECT DISTINCT ON (y.code) y.id FROM role_profile y      -- действующие версии
                           WHERE y.is_active AND y.approved_by IS NOT NULL AND y.approved_at IS NOT NULL
                           ORDER BY y.code, y.approved_at DESC, y.id DESC))
        RETURNING a.id""", (now, agent_id(conn), code, code))]


def rescore_all(conn_factory: ConnFactory, now: datetime | None = None) -> JobStats:
    """hh-integration S10, один раз после выпуска: все люди по действующим версиям профилей; открытые сигналы,
    чья должность теперь не засчитана (_no_core), — dismissed; итог — agent_change kind «rescore». Пачками."""
    now = now or datetime.now(UTC)
    stats = JobStats()
    last = 0
    while True:
        with conn_factory() as conn:
            profiles = current_profiles(conn)
            ids = [r["id"] for r in rows(conn, "SELECT id FROM person WHERE id > %s ORDER BY id LIMIT %s",
                                         (last, BATCH))]
            for pid in ids:
                stats.changed += sum("_no_core" in x["s"].features for x in rescore_person(conn, pid, profiles))
        if not ids:
            break
        stats.seen += len(ids)
        last = ids[-1]
    with conn_factory() as conn:
        dismissed = dismiss_no_core(conn, now)
        prm = params(conn)
        run(conn, """INSERT INTO agent_change (kind, before, after, applied_at, note)
                     VALUES ('rescore', NULL, %s, %s, %s)""",
            (j({"rule": "_no_core", "core_title_min": prm.core_title_min, "persons": stats.seen,
                "no_core": stats.changed, "dismissed": len(dismissed)}), now,
             f"Переоценка всех людей: без совпадения навыков и названия должность не засчитана "
             f"(порог названия {prm.core_title_min:g}); людей {stats.seen}, не засчитано пар {stats.changed}, "
             f"закрыто сигналов {len(dismissed)}"))
    stats.extra = {"dismissed": len(dismissed), "no_core": stats.changed}
    return stats

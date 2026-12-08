"""Связь вакансии портала с вакансией hh (hh-integration S1, S4). Право — vacancy.edit с границей видимости
(AD-7): чужая вакансия — 404, как будто её нет. К hh — только GET через hh.Api; отказ hh — 503 с кодом спеки."""
from __future__ import annotations

from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from .. import auth, hh, hh_responses, jobs, scope
from ..clock import Clock
from ..db import ConnFactory, setting
from ..deps import get_clock, get_conn_factory, get_hh_http
from ..http import PageBudget, RateLimiter

router = APIRouter()
Editor = Annotated[tuple[auth.User, scope.Scope], Depends(auth.require_scoped("vacancy.edit"))]
Conn = Annotated[ConnFactory, Depends(get_conn_factory)]
Now = Annotated[Clock, Depends(get_clock)]
Http = Annotated[httpx.Client, Depends(get_hh_http)]
NOT_FOUND = HTTPException(404, {"error": "not_found", "message": "Не найдено"})


def _active(conn_factory: ConnFactory, http: httpx.Client, clock: Clock) -> list[dict]:
    """Активные вакансии компании на hh; отказ hh — 503 с кодом (hh_auth, hh_no_access, hh_unavailable)."""
    with conn_factory() as conn:
        pages = int(setting(conn, "hh_responses_max_pages", 100))
    api = hh.Api(conn_factory, http, clock, RateLimiter(clock), PageBudget(pages, jobs.JobStats()))
    try:
        return api.vacancies()
    except (jobs.JobError, hh.BudgetExhausted, httpx.HTTPError) as e:
        code = hh.refusal(e)
        raise HTTPException(503, {"error": code, "message": _cap(hh.REFUSALS[code])}) from None


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _refused(e: hh_responses.Refused) -> HTTPException:
    return HTTPException(e.status, {"error": e.code, "message": str(e), **e.data})


@router.get("/api/hh/vacancies")
def hh_vacancies(us: Editor, conn_factory: Conn, http: Http, clock: Now):
    active = _active(conn_factory, http, clock)
    with conn_factory() as conn:
        return hh_responses.hh_vacancies(conn, active, us[1].vacancy_ok)


class LinkIn(BaseModel):
    hh_vacancy_id: str


@router.put("/api/vacancy/{vacancy_id}/hh-link")
def link(vacancy_id: int, body: LinkIn, us: Editor, conn_factory: Conn, http: Http, clock: Now):
    hh_id = body.hh_vacancy_id.strip()
    if not hh_responses.valid_id(hh_id):
        raise HTTPException(422, {"error": "validation", "message": "Неверный номер вакансии hh"})
    try:
        with conn_factory() as conn:     # до запроса к hh: закрытая, чужая, занятая — без расхода запросов
            hh_responses.check_link(conn, vacancy_id, hh_id, us[1].vacancy_ok)
        active = _active(conn_factory, http, clock)
        with conn_factory() as conn:
            return hh_responses.link(conn, vacancy_id, hh_id, active, us[0].id, clock.now(), us[1].vacancy_ok)
    except hh_responses.NotFound:
        raise NOT_FOUND from None
    except hh_responses.Refused as e:
        raise _refused(e) from None


@router.delete("/api/vacancy/{vacancy_id}/hh-link", status_code=204)
def unlink(vacancy_id: int, us: Editor, conn_factory: Conn, clock: Now):
    try:
        with conn_factory() as conn:
            hh_responses.unlink(conn, vacancy_id, us[0].id, clock.now(), us[1].vacancy_ok)
    except hh_responses.NotFound:
        raise NOT_FOUND from None
    return Response(status_code=204)

"""Закладка «В портал» (hh-integration S6, S7): превью резюме hh и «Добавить». Право — person.take с границей
видимости (AD-7): чужая вакансия — 404 и не в списке открытых. Превью к hh не ходит; «Добавить» — GET /resumes/{id}
через hh.Api и общий шлюз. id резюме — по шаблону до любого запроса: путь принимает что угодно, чтобы и подсунутое
с «/» получило 422, а не попало дальше."""
from __future__ import annotations

from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import auth, hh, hh_add, hh_responses, jobs, scope
from ..clock import Clock
from ..db import ConnFactory
from ..deps import get_clock, get_conn_factory, get_hh_http
from ..http import PageBudget, RateLimiter

router = APIRouter()
Taker = Annotated[tuple[auth.User, scope.Scope], Depends(auth.require_scoped("person.take"))]
Conn = Annotated[ConnFactory, Depends(get_conn_factory)]
Now = Annotated[Clock, Depends(get_clock)]
Http = Annotated[httpx.Client, Depends(get_hh_http)]
BAD_RID = HTTPException(422, {"error": "bad_resume_id", "message": "Откройте резюме на hh и нажмите закладку ещё раз"})


@router.get("/api/hh/resume/{rid:path}")
def preview(rid: str, us: Taker, conn_factory: Conn, clock: Now):
    if not hh_add.valid_rid(rid):
        raise BAD_RID
    with conn_factory() as conn:
        return hh_add.preview(conn, rid, clock.now(), us[1].vacancy_ok)


class AddIn(BaseModel):
    vacancy_id: int


@router.post("/api/hh/resume/{rid:path}/add")
def add(rid: str, body: AddIn, us: Taker, conn_factory: Conn, http: Http, clock: Now):
    if not hh_add.valid_rid(rid):
        raise BAD_RID
    api = hh.Api(conn_factory, http, clock, RateLimiter(clock),
                 PageBudget(len(hh.RETRY_DELAYS) + 1, jobs.JobStats()))
    try:
        return hh_add.add(conn_factory, api, rid, body.vacancy_id, us[0].id, clock.now(), us[1].vacancy_ok)
    except hh_responses.NotFound:
        raise HTTPException(404, {"error": "not_found", "message": "Вакансия не найдена"}) from None
    except hh_responses.Refused as e:
        raise HTTPException(e.status, {"error": e.code, "message": str(e), **e.data}) from None

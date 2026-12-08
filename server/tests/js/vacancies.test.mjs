// «Вакансии»: тексты карточек, закрытие с комментарием, форма новой вакансии (S21–S23, S38)
import assert from "node:assert/strict";
import test from "node:test";

import { minFromError } from "../../web/js/decisions-model.js";
import {
  CLOSE_HINT, CLOSE_REASONS, SOURCING_NO, SOURCING_YES, buildVacancy, closePayload, closeResult, closedText, createdToast, daysBetween,
  isStarving, openText, originText, otherOpen, profileChoices, reopenToast, sourcingContinues, sourcingLegend, sourcingStopped,
  staffChoices, vacancyTitle, MANAGER_HINT,
} from "../../web/js/screens/vacancies-model.js";

const NOW = new Date(2026, 9, 29);
const OPEN = { id: 1, title: "Ведущий инженер-электронщик", headcount: 1, opened_at: "2026-10-11", target_date: null, state: "open",
  origin: "recruiter", norm_days: 45, open_days: 18, in_work: 8 };

test("заголовок карточки: название и число ставок словами", () => {
  assert.equal(vacancyTitle({ ...OPEN, headcount: 1 }), "Ведущий инженер-электронщик · 1 ставка");
  assert.equal(vacancyTitle({ ...OPEN, title: "Менеджер", headcount: 3 }), "Менеджер · 3 ставки");
  assert.equal(vacancyTitle({ ...OPEN, headcount: 5 }), "Ведущий инженер-электронщик · 5 ставок");
});

test("открытая вакансия: сколько дней из нормы, сколько в работе, откуда", () => {
  assert.equal(openText(OPEN, NOW), "Открыта 18 дней из 45 · в работе 8 человек · источник: завёл рекрутер");
  assert.equal(openText({ ...OPEN, open_days: 1, in_work: 1 }, NOW), "Открыта 1 день из 45 · в работе 1 человек · источник: завёл рекрутер");
  assert.equal(openText({ ...OPEN, open_days: 0, in_work: 2 }, NOW), "Открыта 0 дней из 45 · в работе 2 человека · источник: завёл рекрутер");
  assert.equal(openText({ ...OPEN, target_date: "2026-11-15" }, NOW),
    "Открыта 18 дней из 45 · в работе 8 человек · срок до 15 ноября · источник: завёл рекрутер");
});

test("источники вакансии по-русски", () => {
  assert.equal(originText("recruiter"), "завёл рекрутер");
  assert.equal(originText("request_1c"), "заявка из 1С");
  assert.equal(originText("hh_publication"), "публикация на hh");
  assert.equal(originText("что-то"), "что-то");
});

test("вакансия «голодает», когда открыта дольше нормы", () => {
  assert.equal(isStarving({ open_days: 46, norm_days: 45 }), true);
  assert.equal(isStarving({ open_days: 45, norm_days: 45 }), false);
  assert.equal(isStarving({ open_days: 3, norm_days: null }), false);
});

test("дни между датами", () => {
  assert.equal(daysBetween("2026-09-01", "2026-09-27"), 26);
  assert.equal(daysBetween("2026-10-29", "2026-10-29"), 0);
  assert.equal(daysBetween(null, "2026-10-29"), null);
});

test("закрытая вакансия: дата, срок работы и что подбор продолжается", () => {
  assert.equal(closedText({ opened_at: "2026-09-01", closed_at: "2026-09-27" }, NOW),
    "Закрыта 27 сентября, была открыта 26 дней. Подбор по позиции продолжается: профиль активен, наблюдение не остановлено.");
  assert.equal(closedText({ opened_at: "2026-09-01", closed_at: null }, NOW), "Закрыта. Подбор по позиции продолжается: профиль активен, наблюдение не остановлено.");
});

test("подсказки окна закрытия — про вопрос «Продолжать поиск» и причины", () => {
  assert.ok(CLOSE_HINT.includes("продолжать ли поиск людей по должности"));
  assert.ok(!CLOSE_HINT.includes("не останавливает подбор"));   // теперь решает рекрутер, а не правило «всегда продолжается»
  assert.deepEqual(CLOSE_REASONS, ["человек вышел на работу", "потребность закрыта внутренним переводом", "заявка отозвана заказчиком",
    "ставка заморожена бюджетом", "требования изменились, нужен другой профиль"]);
  assert.equal(closeResult(230), "Вакансия закрыта, комментарий на 230 знаков записан. Подбор по должности продолжается: профиль активен, наблюдение не остановлено.");
});

test("422 на закрытии: число знаков берётся из текста сервера «Проверьте: комментарий не короче 150 знаков»", () => {
  assert.equal(minFromError({ status: 422, code: "validation", message: "Проверьте: комментарий не короче 150 знаков" }, 200), 150);
  assert.equal(minFromError({ code: "comment_too_short", message: "Комментарий не короче 250 знаков" }, 200), 250);
  assert.equal(minFromError({ status: 409, code: "conflict", message: "Нельзя: вакансия уже закрыта" }, 200), 200);
});

test("профили для новой вакансии: только утверждённые, по подразделению и названию", () => {
  const items = [
    { id: 3, title: "Инженер ОТК", dept: "ОТК", state: "approved" },
    { id: 1, title: "Ведущий инженер", dept: "Инженерные разработки", state: "approved" },
    { id: 2, title: "Черновик из ДИ", dept: "Продажи", state: "draft" },
    { id: 4, title: "Ждёт", dept: "Продажи", state: "pending" },
    { id: 5, title: "Аналитик", dept: "Инженерные разработки", state: "approved" },
  ];
  assert.deepEqual(profileChoices(items).map((p) => [p.id, p.label]), [
    [5, "Аналитик — Инженерные разработки"], [1, "Ведущий инженер — Инженерные разработки"], [3, "Инженер ОТК — ОТК"]]);
  assert.deepEqual(profileChoices([]), []);
  assert.deepEqual(profileChoices(null), []);
});

test("S21: форма новой вакансии собирает тело запроса и проверяет поля", () => {
  assert.deepEqual(buildVacancy({ profileId: "4", title: "  Инженер ОТК  ", headcount: "2", targetDate: "2026-12-01", recruiterId: "7", hiringManagerId: "12" }),
    { ok: true, payload: { role_profile_id: 4, title: "Инженер ОТК", headcount: 2, target_date: "2026-12-01", recruiter_id: 7, hiring_manager_id: 12 } });
  assert.deepEqual(buildVacancy({ profileId: "4", title: "Инженер", headcount: "1", targetDate: "", recruiterId: "7", hiringManagerId: "12" }),
    { ok: true, payload: { role_profile_id: 4, title: "Инженер", headcount: 1, recruiter_id: 7, hiring_manager_id: 12 } });   // без срока поле не уходит
  assert.equal(buildVacancy({ profileId: "", title: "Инженер", headcount: "1" }).error, "Выберите профиль должности");
  assert.equal(buildVacancy({ profileId: "4", title: "   ", headcount: "1" }).error, "Введите название вакансии");
  assert.equal(buildVacancy({ profileId: "4", title: "А", headcount: "0" }).error, "Ставок должно быть не меньше одной");
  assert.equal(buildVacancy({ profileId: "4", title: "А", headcount: "1.5" }).error, "Ставок должно быть не меньше одной");
  assert.equal(buildVacancy({ profileId: "4", title: "А", headcount: "" }).error, "Ставок должно быть не меньше одной");
});

test("S12: форма вакансии — ответственный HR и руководитель-заказчик обязательны и уходят в запрос", () => {
  const base = { profileId: "4", title: "Инженер", headcount: "1", targetDate: "" };
  assert.deepEqual(buildVacancy({ ...base, recruiterId: "7", hiringManagerId: "12" }),
    { ok: true, payload: { role_profile_id: 4, title: "Инженер", headcount: 1, recruiter_id: 7, hiring_manager_id: 12 } });
  assert.equal(buildVacancy({ ...base, recruiterId: "", hiringManagerId: "12" }).error, "Выберите ответственного HR");
  assert.equal(buildVacancy({ ...base, recruiterId: "7", hiringManagerId: "" }).error, "Выберите руководителя-заказчика");
  assert.equal(buildVacancy({ ...base, recruiterId: "7", hiringManagerId: "x" }).error, "Выберите руководителя-заказчика");
});

test("S12: списки сотрудников для формы — подпись с подразделением; ответственный по умолчанию — я", () => {
  const items = [{ id: 7, full_name: "Петрова Анна", org_unit: "Отдел управления персоналом" }, { id: 8, full_name: "Сидоров Пётр", org_unit: null }];
  const hr = staffChoices(items, 8);
  assert.deepEqual(hr.options, [{ id: 7, label: "Петрова Анна — Отдел управления персоналом" }, { id: 8, label: "Сидоров Пётр" }]);
  assert.equal(hr.selected, 8);
  assert.equal(staffChoices(items, 99).selected, null);   // меня в списке нет: выбирают вручную
  assert.deepEqual(staffChoices(null, 8), { options: [], selected: null });
  assert.equal(MANAGER_HINT, "Выберите вручную");
});

// ------------------------------------------------------------------ funnel-report T12: пауза и плашки набора

import { PAUSE_HINT, PAUSE_TOAST, RESUME_TOAST, pauseLabel, stageChips } from "../../web/js/screens/vacancies-model.js";

test("S14: пауза — кнопка по состоянию вакансии, подтверждение объясняет про срок ведения", () => {
  assert.equal(pauseLabel({ state: "open" }), "Поставить на паузу");
  assert.equal(pauseLabel({ state: "on_hold" }), "Снять с паузы");
  assert.equal(PAUSE_HINT, "Дни паузы не войдут в срок ведения. Отмечать итоги этапов на паузе можно, новых людей брать нельзя.");
  assert.equal(PAUSE_TOAST, "Вакансия на паузе");
  assert.equal(RESUME_TOAST, "Пауза снята");
});

test("S3, S4: плашки набора на карточке — «этапы ждут утверждения» (o), «набор отклонён» (r)", () => {
  assert.deepEqual(stageChips({ stages_pending: true, stages_declined: false }), [{ text: "этапы ждут утверждения", tone: "o" }]);
  assert.deepEqual(stageChips({ stages_pending: false, stages_declined: true }), [{ text: "набор отклонён", tone: "r" }]);
  assert.deepEqual(stageChips({ stages_pending: false, stages_declined: false }), []);
  assert.deepEqual(stageChips({}), []);
});

// ------------------------------------------------------------------ hh-integration S9: «Продолжать поиск людей по должности?»

const SALES = { id: 7, title: "Менеджер по продажам", role_code: "sales", state: "open", keep_sourcing: null, sourcing_paused: false };

test("S9: вопрос и два ответа без умолчания — тексты из спеки", () => {
  assert.equal(sourcingLegend("Менеджер по продажам"), "Продолжать поиск людей по должности «Менеджер по продажам»?");
  assert.equal(SOURCING_YES, "Да — люди копятся для следующей вакансии");
  assert.equal(SOURCING_NO, "Нет — не собирать и не показывать, пока по должности нет открытой вакансии");
});

test("S9: другая открытая вакансия того же кода — вопрос не задаётся, есть строка «поиск продолжится»", () => {
  const open = [SALES, { ...SALES, id: 8, title: "Менеджер по продажам (Казань)" }, { id: 9, role_code: "lawyer", state: "open", title: "Юрист" }];
  assert.equal(otherOpen(SALES, open).id, 8);
  assert.equal(otherOpen(open[1], open).id, 7);
  assert.equal(otherOpen({ id: 9, role_code: "lawyer" }, open), null);   // у юриста других нет — вопрос нужен
  assert.equal(otherOpen(SALES, [SALES]), null);
  assert.equal(otherOpen(SALES, [SALES, { ...SALES, id: 8, state: "on_hold" }]).id, 8);   // на паузе — вакансия всё ещё есть
  assert.equal(otherOpen({ id: 7 }, open), null);   // кода должности нет — не гадаем, спрашиваем
  assert.equal(sourcingContinues({ title: "Менеджер по продажам (Казань)" }), "По должности открыта «Менеджер по продажам (Казань)» — поиск продолжится");
});

test("S9: тело закрытия — комментарий и ответ; без вопроса keep_sourcing не уходит", () => {
  assert.deepEqual(closePayload("Вышел", true), { comment: "Вышел", keep_sourcing: true });
  assert.deepEqual(closePayload("  Вышел  ", false), { comment: "Вышел", keep_sourcing: false });
  assert.deepEqual(closePayload("Вышел", null), { comment: "Вышел" });
  assert.deepEqual(closePayload(".", undefined), { comment: "." });
});

test("S9: итог закрытия — «нет» останавливает поиск, остальное — продолжается", () => {
  assert.equal(closeResult(230), "Вакансия закрыта, комментарий на 230 знаков записан. Подбор по должности продолжается: профиль активен, наблюдение не остановлено.");
  assert.equal(closeResult(1, true), "Вакансия закрыта, комментарий на 1 знак записан. Подбор по должности продолжается: профиль активен, наблюдение не остановлено.");
  assert.equal(closeResult(5, false), "Вакансия закрыта, комментарий на 5 знаков записан. Поиск людей по должности остановлен: он включится с новой вакансией по должности.");
});

test("S9: закрытая карточка — «поиск остановлен» только у вакансии, которая его остановила", () => {
  const stopped = { opened_at: "2026-09-01", closed_at: "2026-09-27", keep_sourcing: false, sourcing_paused: true };
  assert.equal(sourcingStopped(stopped), true);
  assert.equal(sourcingStopped({ ...stopped, sourcing_paused: false }), false);   // с тех пор открыта новая вакансия
  assert.equal(sourcingStopped({ ...stopped, keep_sourcing: true }), false);
  assert.equal(sourcingStopped({ ...stopped, keep_sourcing: null }), false);
  assert.equal(closedText(stopped, NOW),
    "Закрыта 27 сентября, была открыта 26 дней. Поиск людей по должности остановлен: он включится с новой вакансией по должности.");
});

test("S9: тосты — новая вакансия и «Открыть заново» включают поиск", () => {
  assert.equal(createdToast(true), "Вакансия заведена. Поиск людей по должности снова включён");
  assert.equal(createdToast(false), "Вакансия заведена");
  assert.equal(reopenToast(true), "Вакансия открыта заново. Поиск людей по должности снова включён");
  assert.equal(reopenToast(false), "Вакансия открыта заново, наблюдение уже велось");
});

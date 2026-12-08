-- 015 (hh-integration S8): комментарий к закрытию вакансии и решениям «отложить» и «не наш» — обязателен, любой
-- длины. СУБД больше не требует 200 знаков, только непустой текст.
-- contract: ослабление, v1.3.0 длину проверяет по settings; Откат: да
ALTER TABLE vacancy DROP CONSTRAINT IF EXISTS vacancy_close_comment_ck;
ALTER TABLE vacancy ADD CONSTRAINT vacancy_close_comment_ck
    CHECK (state <> 'closed' OR char_length(btrim(coalesce(close_comment, ''))) >= 1);

ALTER TABLE decision_log DROP CONSTRAINT IF EXISTS decision_log_comment_check;
ALTER TABLE decision_log ADD CONSTRAINT decision_log_comment_check CHECK (char_length(btrim(comment)) >= 1);

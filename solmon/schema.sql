-- Своё у solmon. Алерты, живые карточки, отброшенные и засечки минта — в общих таблицах (monitor/store/schema.sql).

-- Программы, чей деплой мы видели. Байткод читается один раз на деплой, поэтому признаки хранятся здесь.
CREATE TABLE IF NOT EXISTS programs (
  programdata  TEXT PRIMARY KEY,
  program      TEXT NOT NULL,
  deploy_slot  BIGINT NOT NULL,
  deploy_ts    BIGINT NOT NULL,
  first_ts     BIGINT,
  name         TEXT,
  protocol     TEXT,
  tick         TEXT,
  amount       TEXT,
  supply       BIGINT,
  instructions TEXT NOT NULL,
  domains      TEXT NOT NULL,
  calls        TEXT NOT NULL,
  authority    TEXT
);
CREATE INDEX IF NOT EXISTS ix_programs_deploy ON programs (deploy_slot);

-- Где остановились: слот последнего обхода деплоев, последняя подпись опрошенной программы.
CREATE TABLE IF NOT EXISTS state (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

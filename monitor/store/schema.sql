CREATE TABLE IF NOT EXISTS alerts (
  id           TEXT PRIMARY KEY,
  chain        TEXT NOT NULL,
  contract     TEXT NOT NULL,
  signal       TEXT NOT NULL,
  bucket_start BIGINT NOT NULL,
  value        DOUBLE PRECISION,
  mean         DOUBLE PRECISION,
  std          DOUBLE PRECISION,
  z            DOUBLE PRECISION,
  payload      TEXT NOT NULL,
  delivery     TEXT,
  created_at   BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_alerts_key_created ON alerts (chain, contract, signal, created_at);

-- Прогресс минта между засечками (алерты mint_erc721 и S14 по NFT). Своя таблица: события живут часы, бакеты —
-- двое суток, а «уже было неделю назад» должно переживать и то и другое.
CREATE TABLE IF NOT EXISTS mint_progress (
  chain          TEXT NOT NULL,
  contract       TEXT NOT NULL,
  first_ts       BIGINT NOT NULL,
  first_supply   INTEGER,
  last_ts        BIGINT NOT NULL,
  last_supply    INTEGER,
  last_supply_ts BIGINT,
  detections     INTEGER NOT NULL DEFAULT 1,
  supply_method  TEXT,
  max_supply     INTEGER,
  updated_at     BIGINT NOT NULL,
  PRIMARY KEY (chain, contract)
);

-- Отброшенные алерты, свёрнутые по часу: горячий контракт под cooldown иначе писал бы строку каждую минуту.
-- reason: ignore | mute | cooldown | quarantine | suppressed; detail — последняя причина словами.
CREATE TABLE IF NOT EXISTS alert_drops (
  chain       TEXT NOT NULL,
  contract    TEXT NOT NULL,
  signal      TEXT NOT NULL,
  reason      TEXT NOT NULL,
  hour_start  BIGINT NOT NULL,
  count       INTEGER NOT NULL,
  first_at    BIGINT NOT NULL,
  last_at     BIGINT NOT NULL,
  detail      TEXT,
  PRIMARY KEY (chain, contract, signal, reason, hour_start)
);
CREATE INDEX IF NOT EXISTS ix_alert_drops_hour ON alert_drops (hour_start);

-- Сообщение канала, которое показывает предмет сейчас: повтор правит его, а не шлёт новое (monitor/alerts/live.py).
-- subject — контракт алерта, у газа — контракт-виновник; seen_at — последний алерт о предмете.
CREATE TABLE IF NOT EXISTS live_cards (
  sink        TEXT NOT NULL,
  chain       TEXT NOT NULL,
  signal      TEXT NOT NULL,
  subject     TEXT NOT NULL,
  message_id  TEXT NOT NULL,
  stage       INTEGER NOT NULL DEFAULT 0,
  posted_at   BIGINT NOT NULL,
  seen_at     BIGINT NOT NULL,
  PRIMARY KEY (sink, chain, signal, subject)
);

-- Лента страницы идёт по времени, а ix_alerts_key_created начинается с (chain, contract, signal).
CREATE INDEX IF NOT EXISTS ix_alerts_created ON alerts (created_at);

"""Настройки solmon: пороги — в config.yaml, адреса узлов с ключами и вебхук — только в .env.

Опечатка в ключе файла — ошибка при старте, а не молча не работающий порог.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from monitor.settings import SettingsError

CONFIG = Path(__file__).with_name("config.yaml")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RpcConfig(_Strict):
    http: list[str] = Field(min_length=1)
    ws: list[str] = Field(min_length=1)
    limits: dict[str, int] = Field(default_factory=dict)        # запросов метода за 10 секунд
    timeout_sec: float = Field(default=30, gt=0)


class DeploysConfig(_Strict):
    scan_sec: int = Field(default=300, ge=30)
    horizon_days: float = Field(default=14, gt=0, le=60)


class BlocksConfig(_Strict):
    every: int = Field(default=40, ge=1)
    max_lag_slots: int = Field(default=1200, ge=100)            # отстали сильнее — прыжок к голове


class InscriptionsConfig(_Strict):
    enabled: bool = True
    poll_sec: int = Field(default=60, ge=10)
    window_sec: int = Field(default=3600, ge=60)
    levels: list[int] = Field(default=[15, 50], min_length=1)
    growth: float = Field(default=2, gt=1)
    forget_sec: int = Field(default=86400, ge=3600)
    max_txs_per_poll: int = Field(default=30, ge=1)
    max_programs: int = Field(default=20, ge=1)
    launch_max_age_hours: float = Field(default=48, gt=0)


class ActivityConfig(_Strict):
    enabled: bool = True
    window_sec: int = Field(default=900, ge=60)
    min_txs: int = Field(default=50, ge=1)
    min_people: int = Field(default=8, ge=1)
    sample_txs: int = Field(default=15, ge=1, le=50)
    min_hits: int = Field(default=2, ge=1)
    hits_window_sec: int = Field(default=600, ge=60)
    recheck_sec: int = Field(default=600, ge=60)
    max_age_days: float = Field(default=14, gt=0)
    ignore_calls: list[str] = Field(default_factory=list)


class MintsConfig(_Strict):
    enabled: bool = True
    window_sec: int = Field(default=3600, ge=60)
    min_mints: int = Field(default=50, ge=1)
    min_minters: int = Field(default=10, ge=1)
    ratio: float = Field(default=3, ge=1)
    max_minted: int = Field(default=100_000, ge=1)
    sample_txs: int = Field(default=15, ge=1, le=50)
    min_volume_sol: float = Field(default=2.5, ge=0)
    teams: dict[str, str] = Field(default_factory=dict)


class LaunchesConfig(_Strict):
    enabled: bool = True
    scan_sec: int = Field(default=1800, ge=60)
    min_supply: int = Field(default=300, ge=1)
    min_phases: int = Field(default=2, ge=1)
    horizon_days: float = Field(default=45, gt=0)
    remind_sec: int = Field(default=3600, ge=0)


class GasConfig(_Strict):
    enabled: bool = True
    ratio: float = Field(default=2, gt=1)
    min_payers: int = Field(default=10, ge=1)
    window_sec: int = Field(default=300, ge=60)
    min_blocks: int = Field(default=20, ge=1)
    recheck_sec: int = Field(default=60, ge=10)


class SalesConfig(_Strict):
    enabled: bool = True
    window_sec: int = Field(default=3600, ge=60)
    min_payers: int = Field(default=2, ge=2)
    min_payments: int = Field(default=100, ge=1)
    sample_txs: int = Field(default=20, ge=5, le=50)
    min_people: float = Field(default=0.6, gt=0, le=1)
    ratio: float = Field(default=10, ge=1)
    min_sol: float = Field(default=0.01, gt=0)
    min_usd: float = Field(default=0.9, gt=0)


class AlertsConfig(_Strict):
    cooldown_sec: int = Field(default=1800, ge=0)
    repeat_cooldown_sec: int = Field(default=300, ge=0)
    suppress_cooldown_sec: int = Field(default=900, ge=0)
    repeat_window_sec: int = Field(default=86400, ge=60)
    cooldown_overrides: dict[str, int] = Field(default_factory=dict)
    max_attempts: int = Field(default=5, ge=1)
    min_interval_sec: float = Field(default=2.0, ge=0)
    revive_after_sec: int = Field(default=21600, ge=0)
    push_text_sec: float | None = Field(default=10, gt=0, le=300)
    colors: dict[str, int] = Field(default_factory=dict)


class Config(_Strict):
    db: str = "sqlite:///./solmon.db"
    rpc: RpcConfig
    deploys: DeploysConfig = DeploysConfig()
    blocks: BlocksConfig = BlocksConfig()
    inscriptions: InscriptionsConfig = InscriptionsConfig()
    activity: ActivityConfig = ActivityConfig()
    mints: MintsConfig = MintsConfig()
    launches: LaunchesConfig = LaunchesConfig()
    gas: GasConfig = GasConfig()
    sales: SalesConfig = SalesConfig()
    alerts: AlertsConfig = AlertsConfig()


class _Env(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SOLMON_", env_file_encoding="utf-8", extra="ignore")

    rpc_http: str = ""
    rpc_ws: str = ""
    discord_webhook_url: str = ""


class Settings(BaseModel):
    config: Config
    webhook: str | None = None
    secrets: list[str] = Field(default_factory=list)            # что вымарывать из лога


def load_config(path: str | Path = CONFIG) -> Config:
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        return Config.model_validate(data)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise SettingsError(f"{path}: {exc}") from exc


def load_settings(path: str | Path = CONFIG, env_file: str | Path | None = None) -> Settings:
    """env_file=None — файл .env не читается вовсе: пробный запуск обходится публичными узлами и без Discord."""
    config = load_config(path)
    env = _Env(_env_file=env_file)
    http, ws = _csv(env.rpc_http), _csv(env.rpc_ws)
    if http:                                    # свой узел первым, публичные остаются запасными
        config.rpc.http = [*http, *config.rpc.http]
    if ws:
        config.rpc.ws = [*ws, *config.rpc.ws]
    webhook = env.discord_webhook_url.strip() or None
    return Settings(config=config, webhook=webhook, secrets=[*http, *ws, *filter(None, (webhook,))])


def _csv(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]

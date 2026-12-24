"""Настройки канала Discord и ошибка конфигурации."""

from __future__ import annotations

from dataclasses import dataclass


class SettingsError(Exception):
    """Ошибка конфигурации: сообщение предназначено для чтения человеком при старте."""


@dataclass(frozen=True)
class DiscordConfig:
    webhook_url: str




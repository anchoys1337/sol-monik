"""Хранилище: фасад над БД и репозиториями таблиц."""

from __future__ import annotations

from monitor.store.alerts import AlertsRepo
from monitor.store.db import Database
from monitor.store.drops import DropsRepo
from monitor.store.live_cards import LiveCardsRepo
from monitor.store.mint_progress import MintProgressRepo


class Store:
    def __init__(self, db: Database):
        self.db = db
        self.alerts = AlertsRepo(db)
        self.mint_progress = MintProgressRepo(db)
        self.drops = DropsRepo(db)
        self.live_cards = LiveCardsRepo(db)

    @classmethod
    async def open(cls, db_url: str) -> "Store":
        db = await Database.open(db_url)
        try:
            await db.migrate()
        except BaseException:
            await db.close()  # иначе поток aiosqlite не даст процессу завершиться
            raise
        return cls(db)

    def transaction(self):
        return self.db.transaction()

    async def close(self) -> None:
        await self.db.close()



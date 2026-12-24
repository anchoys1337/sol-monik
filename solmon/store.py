"""База solmon: таблицы EVM-монитора (алерты, живые карточки, засечки минта) и две свои."""

from __future__ import annotations

import json
from pathlib import Path

from monitor.store import Store
from monitor.store.db import Database, schema_statements
from solmon.programs import ProgramInfo

SCHEMA = Path(__file__).with_name("schema.sql")
_LISTS = ("instructions", "domains", "calls")


class ProgramsRepo:
    def __init__(self, db: Database):
        self._db = db

    async def save(self, info: ProgramInfo) -> None:
        """Новый деплой той же программы заменяет признаки, но первый деплой, если он уже известен, остаётся."""
        row = {name: getattr(info, name) for name in ProgramInfo.__dataclass_fields__}
        row.update({name: json.dumps(sorted(row[name]) if name == "calls" else list(row[name])) for name in _LISTS})
        columns = ", ".join(row)
        updates = ", ".join(f"{name} = excluded.{name}" for name in row if name not in ("programdata", "first_ts"))
        async with self._db.transaction():
            await self._db.execute(
                f"INSERT INTO programs ({columns}) VALUES ({', '.join('?' * len(row))}) ON CONFLICT (programdata) "
                f"DO UPDATE SET {updates}, first_ts = COALESCE(excluded.first_ts, programs.first_ts)",
                tuple(row.values()))

    async def since(self, slot: int) -> list[ProgramInfo]:
        rows = await self._db.fetchall("SELECT * FROM programs WHERE deploy_slot >= ?", (slot,))
        return [_info(row) for row in rows]


class StateRepo:
    def __init__(self, db: Database):
        self._db = db

    async def get(self, key: str) -> str | None:
        row = await self._db.fetchone("SELECT value FROM state WHERE key = ?", (key,))
        return row["value"] if row else None

    async def set(self, key: str, value: str) -> None:
        async with self._db.transaction():
            await self._db.execute("INSERT INTO state (key, value) VALUES (?, ?) "
                                   "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))


class SolStore(Store):
    def __init__(self, db: Database):
        super().__init__(db)
        self.programs = ProgramsRepo(db)
        self.state = StateRepo(db)

    async def last_told(self, key: tuple[str, str, str]) -> tuple[float, int] | None:
        """Значение и время последнего алерта с этим ключом."""
        row = await self.db.fetchone("SELECT value, created_at FROM alerts WHERE chain = ? AND contract = ? AND signal = ? "
                                     "ORDER BY created_at DESC LIMIT 1", key)
        return (float(row["value"]), int(row["created_at"])) if row else None

    async def teams(self) -> dict[str, str]:
        """Хозяин коллекции или программы, о минте которой была карточка → как она называлась."""
        rows = await self.db.fetchall(
            "SELECT json_extract(payload, '$.details.owner') AS owner, contract, "
            "json_extract(payload, '$.contract_label') AS name FROM alerts ORDER BY created_at")
        return {row["owner"]: row["name"] or row["contract"] for row in rows if row["owner"]}

    @classmethod
    async def open(cls, db_url: str) -> "SolStore":
        store = await super().open(db_url)
        try:
            for statement in schema_statements(SCHEMA.read_text(encoding="utf-8")):
                await store.db.execute(statement)
            columns = {row["name"] for row in await store.db.fetchall("PRAGMA table_info(programs)")}
            if "authority" not in columns:      # база первой версии, 23.12.2026
                await store.db.execute("ALTER TABLE programs ADD COLUMN authority TEXT")
        except BaseException:
            await store.close()                 # иначе поток aiosqlite не даст процессу завершиться
            raise
        return store


def _info(row) -> ProgramInfo:
    values = {name: row[name] for name in ProgramInfo.__dataclass_fields__}
    values.update(instructions=tuple(json.loads(row["instructions"])), domains=tuple(json.loads(row["domains"])),
                  calls=frozenset(json.loads(row["calls"])))
    return ProgramInfo(**values)

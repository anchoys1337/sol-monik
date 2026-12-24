"""Учёт программ: кто задеплоен за последние дни и что у них в байткоде.

Счёт с байткодом хранит слот последнего деплоя, и узел умеет отобрать счета по старшим байтам этого слота. Поэтому
все деплои за четыре часа — один запрос, а новая программа видна при ближайшем обходе. Байткод читается один раз на
деплой. Замер 22.12.2026: 150–250 программ в сутки доживают до следующего дня.
"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass

from solmon.base58 import b58encode
from solmon.fingerprint import PROGRAMDATA_HEADER, fingerprint
from solmon.programs import ProgramInfo
from solmon.rpc import SLOT_WINDOW, Deploy, RpcFailed, SolanaRpc
from solmon.store import SolStore

log = logging.getLogger("solmon.registry")

SLOTS_PER_SEC = 4.61                    # замер 22.12.2026 по пяти часам; на минуты точности хватает
PAGE = 1000
BULK = 30                               # с этого числа незнакомых программ их адреса дешевле взять одним списком
EDGE_SLOTS = 3000                       # столько после смены окна ещё проверяется прошлое: обход раз в 5–10 минут


@dataclass(frozen=True)
class SlotClock:
    """Время слота по одной известной паре: темп сети ровный."""

    slot: int
    now: int

    def ts(self, slot: int) -> int:
        return self.now - round((self.slot - slot) / SLOTS_PER_SEC)


class ProgramRegistry:
    def __init__(self, rpc: SolanaRpc, store: SolStore, *, horizon_days: float):
        self._rpc, self._store = rpc, store
        self._horizon = round(horizon_days * 86400 * SLOTS_PER_SEC)
        self._state_key = f"deploys_scanned:{horizon_days:g}"       # горизонт увеличили — обход начинается заново
        self._by_code: dict[str, ProgramInfo] = {}
        self._loaded = False
        self._scanned: int | None = None        # до какого слота обошли деплои
        self.recent: dict[str, ProgramInfo] = {}

    async def scan(self, clock: SlotClock) -> list[ProgramInfo]:
        """Программы, которых ещё не видели, и обновлённые. Неудача на одной не теряет остальных: её найдёт следующий
        обход, пока слот её деплоя попадает в просматриваемые окна."""
        if not self._loaded:
            await self._load(clock.slot)
        start = clock.slot - self._horizon
        if self._scanned is not None:
            start = max(start, self._scanned - EDGE_SLOTS)
        fresh: list[Deploy] = []
        for window in range(max(0, start) // SLOT_WINDOW, clock.slot // SLOT_WINDOW + 1):
            fresh += [deploy for deploy in await self._rpc.deploys(window * SLOT_WINDOW) if self._is_new(deploy)]
        names = await self._rpc.all_programs() if len(fresh) >= BULK else None
        found, failed = [], None
        for deploy in sorted(fresh, key=lambda deploy: -deploy.slot):       # свежие первыми: их минт ещё впереди
            try:
                info = await self._read(deploy, clock, names)
            except RpcFailed as exc:
                log.warning("программа %s не прочитана: %s", deploy.programdata, exc)
                failed = min(failed or deploy.slot, deploy.slot)
                continue
            if info is not None:
                self._remember(info)
                await self._store.programs.save(info)
                found.append(info)
        self._scanned = clock.slot if failed is None else failed
        await self._store.state.set(self._state_key, str(self._scanned))
        self._forget(clock.slot - self._horizon)
        return found

    async def _load(self, slot: int) -> None:
        for info in await self._store.programs.since(slot - self._horizon):
            self._remember(await self._with_owner(info) if info.protocol and info.authority is None else info)
        saved = await self._store.state.get(self._state_key)
        self._scanned = int(saved) if saved else None
        self._loaded = True

    async def _with_owner(self, info: ProgramInfo) -> ProgramInfo:
        """База первой версии (до 04:24 UTC 23.12.2026) хозяина не хранила, а без него новую версию от той же команды не
        отличить от чужой копии. Дочитывается он только у программ с инскрипциями: их единицы, а всех — тысячи."""
        try:
            header = await self._rpc.account(info.programdata, length=PROGRAMDATA_HEADER)
        except RpcFailed as exc:
            log.warning("хозяин программы %s не прочитан: %s", info.program, exc)
            return info
        owner = _authority(header.data) if header is not None else None
        if owner is None:
            return info
        info = dataclasses.replace(info, authority=owner)
        await self._store.programs.save(info)
        return info

    def _is_new(self, deploy: Deploy) -> bool:
        known = self._by_code.get(deploy.programdata)
        return known is None or known.deploy_slot < deploy.slot

    async def _read(self, deploy: Deploy, clock: SlotClock, names: dict[str, str] | None) -> ProgramInfo | None:
        if names is None:
            program = await self._rpc.program_of(deploy.programdata)
        else:
            program = names.get(deploy.programdata)
        account = await self._rpc.account(deploy.programdata) if program else None
        if program is None or account is None:          # задеплоили и закрыли
            return None
        seen = fingerprint(account.data[PROGRAMDATA_HEADER:])
        return ProgramInfo(programdata=deploy.programdata, program=program, deploy_slot=deploy.slot,
                           deploy_ts=clock.ts(deploy.slot), name=seen.name, protocol=seen.protocol, tick=seen.tick,
                           amount=seen.amount, supply=seen.supply, instructions=seen.instructions, domains=seen.domains,
                           calls=seen.calls, authority=_authority(account.data))

    def _remember(self, info: ProgramInfo) -> None:
        self._by_code[info.programdata] = info
        self.recent[info.program] = info

    def _forget(self, slot: int) -> None:
        for info in [info for info in self._by_code.values() if info.deploy_slot < slot]:
            del self._by_code[info.programdata]
            self.recent.pop(info.program, None)

    async def with_first_deploy(self, program: str) -> ProgramInfo | None:
        """То же с временем первого деплоя: обновление старой программы — не новая. 0 — очень давно."""
        info = self.recent.get(program)
        if info is None or info.first_ts is not None:
            return info
        history = await self._rpc.signatures(info.programdata, limit=PAGE, whole=True)
        first = 0 if len(history) >= PAGE else min((s.ts for s in history if s.ts), default=info.deploy_ts)
        info = dataclasses.replace(info, first_ts=first)
        self._remember(info)
        await self._store.programs.save(info)
        return info


def _authority(data: bytes) -> str | None:
    """Кошелёк с правом обновлять: в заголовке счёта после вида (4 байта) и слота (8) стоит признак и сам ключ."""
    return b58encode(data[13:PROGRAMDATA_HEADER]) if len(data) >= PROGRAMDATA_HEADER and data[12] == 1 else None

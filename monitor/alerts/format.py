"""Текст алерта для Discord: экранирование чужих строк, ссылки на обозреватель, карточка с кнопками."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from monitor.models import Alert, Card, Span

DISCORD_DESCRIPTION_MAX = 4096
DISCORD_TITLE_MAX = 256
DISCORD_AUTHOR_MAX = 256
DISCORD_LINE_MAX = 300               # строка для пуша: сам Discord пускает 2000, но уведомление столько не покажет
DISCORD_URL_MAX = 2048
DISCORD_FIELD_NAME_MAX = 256
DISCORD_FIELD_VALUE_MAX = 1024
DISCORD_FIELDS_MAX = 25
DISCORD_TOTAL_MAX = 6000
DISCORD_BUTTONS_MAX = 5           # в одном ряду
DISCORD_BUTTON_LABEL_MAX = 80
DISCORD_BUTTON_URL_MAX = 512
DETAIL_VALUE_MAX = 500


@dataclass(frozen=True)
class ExplorerLinks:
    tx: str        # шаблон с {} для хэша
    address: str   # шаблон с {} для адреса

    def tx_url(self, tx_hash: str) -> str:
        return self.tx.format(tx_hash)

    def address_url(self, address: str) -> str:
        return self.address.format(address)


def is_address(value: str) -> bool:
    """Сигналы уровня сети (S11) кладут в contract псевдо-адрес: ссылку на explorer по нему строить нельзя."""
    body = value[2:] if value.startswith("0x") else ""
    return len(body) == 40 and all(c in "0123456789abcdefABCDEF" for c in body)


def short_hash(value: str) -> str:
    return f"{value[:6]}…{value[-4:]}" if len(value) > 12 else value


def _num(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def web_links(alert: Alert) -> list[tuple[str, str]]:
    """Ссылки алерта, годные для показа: только http(s) — URL приходят из внешних API."""
    return [(label, url) for label, url in alert.links.items()
            if isinstance(url, str) and url.startswith(("https://", "http://"))]


MUTE_LABEL = "🔇 Заглушить"


def mute_url(base: str | None, alert: Alert) -> str | None:
    """Ссылка на карточку контракта на странице монитора. Она только открывает страницу — глушит кнопка там, GET
    ничего не меняет. У сигналов уровня сети (S11) контракта нет, и ссылки нет."""
    if not base or not is_address(alert.contract):
        return None
    return f"{base.rstrip('/')}/#/c/{alert.chain}/{alert.contract.lower()}?alert={alert.id}"


def metric_line(alert: Alert) -> str:
    """Только само значение. mean, std, z и бакет убраны: это внутренности
    детектора, а время события и так видно по отметке времени сообщения."""
    return f"{alert.metric} = {_num(alert.value)}"


# --- Telegram ----------------------------------------------------------------------------------


# --- Discord -----------------------------------------------------------------------------------

# Тип события словами — для первой строки карточки. Полный список сигналов: alert без своей карточки тоже подписан.
SIGNAL_NAMES = {
    "contract_activity": "активность контракта",
    "mint_erc20": "минт токена",
    "mint_erc721": "минт NFT",
    "approval_spike": "всплеск разрешений",
    "liquidations": "ликвидации",
    "new_pool": "новый пул",
    "liquidity_removal": "снятие ликвидности",
    "watchlist_first_touch": "первое касание",
    "watchlist_cluster": "смарт-мани",
    "fresh_wallet_cluster": "свежие кошельки",
    "dormant_wallet": "спящий кошелёк",
    "flash_loan": "флеш-займ",
    "gas_spike": "газ",
    "admin_upgraded": "админ-событие",
    "admin_ownership": "админ-событие",
    "admin_paused": "админ-событие",
    "identical_deposits": "одинаковые платежи",
    "inscriptions": "инскрипции",
    "test_alert": "проверка канала",
}
PLAIN_CARD_LINES = 6
PUSH_NUMBERS = ("Минт", "Floor")        # какие числа карточки нужны уже в уведомлении

_MD_SPECIALS = "\\*_`~[]|>"


def _md(text: str, limit: int | None = None) -> str:
    """Экранированный текст, при limit — не длиннее. Режется по символам исходного: висячий «\\» съел бы разметку."""
    out: list[str] = []
    size = 0
    for ch in str(text):
        piece = f"\\{ch}" if ch in _MD_SPECIALS else ch
        size += len(piece)
        if limit is not None and size > limit:
            break
        out.append(piece)
    return "".join(out)


def _is_web(url: object) -> bool:
    return isinstance(url, str) and url.startswith(("https://", "http://"))


def _discord_url(url: str) -> str:
    """URL внутри [подпись](url): скобки и пробел закрыли бы ссылку раньше времени."""
    for char, code in (("(", "%28"), (")", "%29"), (" ", "%20"), ("<", "%3C"), (">", "%3E")):
        url = url.replace(char, code)
    return url


def _md_link(label: str, url: str) -> str:
    return f"[{_md(label)}]({_discord_url(url)})"


def _span(span: Span) -> str:
    text = _md_link(span.text, span.url) if _is_web(span.url) else _md(span.text)
    return f"**{text}**" if span.bold else text


def plain_card(alert: Alert, network: str) -> Card:
    """Карточка из полей алерта — для сигналов без своего вида и когда обогащение не удалось."""
    name = alert.contract_label or (short_hash(alert.contract) if is_address(alert.contract) else network)
    title = " ".join(name.split()) + (f" — {alert.headline}" if alert.headline else "")
    facts = [f"{key}: {' '.join(str(value).split())}"[:DETAIL_VALUE_MAX] for key, value in alert.details.items()]
    return Card(kind=SIGNAL_NAMES.get(alert.signal, alert.signal), title=title,
                lines=[(Span(fact),) for fact in facts[:PLAIN_CARD_LINES] or [metric_line(alert)]],
                buttons=dict(web_links(alert)))


def _card_links(alert: Alert, card: Card, links: ExplorerLinks, mute_link: str | None) -> list[tuple[str, str]]:
    """Ссылки карточки: рынок, контракт, транзакция. «Заглушить» — последней, места ей хватает всегда."""
    found = list(card.buttons.items())
    address = card.address or alert.contract
    if is_address(address):
        found.append((card.address_label, links.address_url(address)))
    if card.tx:
        found.append(("Транзакция", links.tx_url(card.tx)))
    fit = [(label[:DISCORD_BUTTON_LABEL_MAX], url) for label, url in found
           if label and _is_web(url) and len(url) <= DISCORD_BUTTON_URL_MAX]
    mute = [(MUTE_LABEL, mute_link)] if mute_link else []
    return fit[:DISCORD_BUTTONS_MAX - len(mute)] + mute


def _kind(card: Card) -> str | None:
    """«Минт NFT». None — с этого слова уже начинается заголовок: «Газ ×4.2», а не «Газ: Газ ×4.2»."""
    if card.title.lower().startswith(card.kind.lower()):
        return None
    return card.kind[:1].upper() + card.kind[1:]


def _push_line(card: Card, network: str) -> str:
    """Текст для пуша: «Минт NFT: Hood Pepe Army — 828 из 1 000 · минт 0.0088 ETH · floor 0.077 ETH · Robinhood».

    Уведомление на телефоне показывает только текст сообщения, и у голой карточки пуш был пустым. Тип и имя — первыми, сеть — последней: уведомление обрезается с конца. Имя пишет автор коллекции, а
    в тексте, в отличие от заголовка карточки, адрес становится живой ссылкой — его рвёт невидимый пробел. Пинги
    выключает allowed_mentions.
    """
    kind = _kind(card)
    head = f"{kind}: {card.title}" if kind else card.title
    numbers = [f"{name.lower()} {card.numbers[name]}" for name in PUSH_NUMBERS if card.numbers.get(name)]
    return _md(" · ".join([head, *numbers, network]).replace("://", ":\u200b//"), DISCORD_LINE_MAX)


def _embed_size(embed: dict) -> int:
    """То, что Discord складывает в общий лимит 6000."""
    return (len(embed["author"]["name"]) + len(embed["title"]) + len(embed.get("description", ""))
            + len(embed.get("footer", {}).get("text", ""))
            + sum(len(f["name"]) + len(f["value"]) for f in embed.get("fields", [])))


def format_discord(alert: Alert, links: ExplorerLinks, color: int, *, network: str | None = None,
                   mute_link: str | None = None, buttons: bool = True, updated: bool = False,
                   push_text: bool = True) -> dict:
    """Тело сообщения вебхука: карточка (embed), под ней ряд кнопок-ссылок и текст для пуша.

    network — имя сети для людей; updated — правится прежнее сообщение: его собственное время старое, поэтому время
    обновления пишется внизу; buttons=False — канал кнопок не принял, ссылки уходят строкой текста; push_text=False —
    без строки над карточкой: всё, что в ней есть, стоит и в карточке.
    """
    network = network or alert.chain
    card = alert.card or plain_card(alert, network)
    heading = " · ".join(part for part in (_kind(card), network) if part)
    embed: dict = {"author": {"name": heading[:DISCORD_AUTHOR_MAX]}, "title": _md(card.title, DISCORD_TITLE_MAX),
                   "color": int(color)}
    address = card.address or alert.contract
    url = card.url or (links.address_url(address) if is_address(address) else None)
    if _is_web(url) and len(url) <= DISCORD_URL_MAX:
        embed["url"] = url
    if _is_web(alert.image_url) and len(alert.image_url) <= DISCORD_URL_MAX:
        embed["thumbnail"] = {"url": alert.image_url}
    if updated:
        embed["footer"] = {"text": "Обновлено"}
        embed["timestamp"] = datetime.fromtimestamp(alert.created_at, tz=timezone.utc).isoformat()

    found = _card_links(alert, card, links, mute_link)
    tail = [] if buttons or not found else [" · ".join(_md_link(label, link) for label, link in found)]
    lines = ["".join(_span(span) for span in line) for line in card.lines]
    fields = [{"name": _md(name, DISCORD_FIELD_NAME_MAX), "value": _md(value, DISCORD_FIELD_VALUE_MAX), "inline": True}
              for name, value in card.numbers.items() if name and value][:DISCORD_FIELDS_MAX]

    def fill() -> dict:
        body = "\n".join([*lines, *tail])
        for key, value in (("description", body), ("fields", fields)):
            if value:
                embed[key] = value
            else:
                embed.pop(key, None)
        return embed

    # Не влезло — уходят числа с конца, потом строки с конца. Строки не режутся: разметка порвалась бы.
    while lines and len("\n".join([*lines, *tail])) > DISCORD_DESCRIPTION_MAX:
        lines.pop()
    while _embed_size(fill()) > DISCORD_TOTAL_MAX and (fields or lines):
        (fields or lines).pop()
    message: dict = {"content": _push_line(card, network) if push_text else "", "embeds": [fill()],
                     "allowed_mentions": {"parse": []}}
    if buttons and found:
        message["components"] = [{"type": 1, "components": [
            {"type": 2, "style": 5, "label": label, "url": link} for label, link in found]}]
    return message

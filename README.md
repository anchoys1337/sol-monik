# SOL monik

A Solana monitor that posts alerts to Discord. It follows the network in real time and writes to your channel when a mint starts to draw a crowd, while it is still open.

What it reports:

- **NFT mints** (Metaplex Core): a collection minted 50+ times in an hour by at least 10 different wallets. The card shows progress, mint price, floor and volume.
- **Upcoming mints**: LaunchMyNFT launches with their date, price and supply, and new collections from teams whose earlier mint drew a crowd.
- **Inscriptions**: a new program with inscription text in its bytecode, which can be spotted before its mint opens, and the wave of minters once 15 wallets join.
- **Gas spikes**: a crowd on one mint that at least doubles the priority fees of the whole network.
- **Payments to one address**: many wallets paying the same price, as in presales and mints by transfer.
- **New programs** that suddenly get many users.

Before an alert goes out, the monitor checks the wallets behind it, so most bot farms, airdrops and services that run all day are filtered out. Each collection gets one card, edited in place as the mint goes on.

It only reads the chain: it holds no keys and never signs or sends transactions. Public RPC nodes are enough, no API keys needed.

Alerts, logs and code comments are in Russian.

## Quick start

Python 3.11+ (tested on 3.14).

```shell
git clone https://github.com/anchoys1337/sol-monik
cd sol-monik
python -m pip install aiohttp aiosqlite pydantic pydantic-settings pyyaml
python -m solmon run --dry
```

`--dry` prints the cards to the console instead of Discord. To post them to a channel, create a `.env` file:

```
SOLMON_DISCORD_WEBHOOK_URL=<your webhook URL>
```

Then send a test card and start the monitor:

```shell
python -m solmon test-alert
python -m solmon run
```

To use your own RPC node, add `SOLMON_RPC_HTTP` and `SOLMON_RPC_WS` to the same file. All thresholds are in [`solmon/config.yaml`](solmon/config.yaml).

## Tests

```shell
python -m pip install pytest pytest-asyncio
python -m pytest -q
```

## Limitations

- Mainnet only. NFT mints are tracked for Metaplex Core collections only.
- On public nodes it makes about 10,000 block requests and downloads about 6 GB a day.
- The LaunchMyNFT account layout was worked out from on-chain data. If the site changes it, launch alerts stop.

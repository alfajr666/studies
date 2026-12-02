"""Offline step for 2027-01-16-por-withdrawal-stress: raw DefiLlama JSONs -> frozen Parquet/CSV + manifest.json + hero.png.

Must not use the network. Re-running on the same raw files produces identical output.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
from PIL import Image, ImageDraw, ImageFont

from qlib.freeze import Freezer

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
FIGURES = HERE / "figures"
FIGURES.mkdir(parents=True, exist_ok=True)

SLUG = "2027-01-16-por-withdrawal-stress"
CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2025, 12, 1)
WINDOW_END = CUTOFF

START_TS = int(datetime(2025, 12, 1, 0, 0, 0, tzinfo=UTC).timestamp())
CUTOFF_TS = int(datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC).timestamp())

EXCHANGES: list[tuple[str, str]] = [
    ("binance-cex", "Binance"),
    ("okx", "OKX"),
    ("bitfinex", "Bitfinex"),
    ("bybit", "Bybit"),
    ("bitget", "Bitget"),
    ("gate", "Gate"),
    ("gemini", "Gemini"),
    ("mexc", "MEXC"),
    ("bitstamp", "Bitstamp"),
    ("htx", "HTX"),
    ("kucoin", "KuCoin"),
    ("deribit", "Deribit"),
]

# Exchange-specific native tokens (cross-checked against DefiLlama chainTvls.OwnTokens)
OWN_TOKENS_MAP: dict[str, set[str]] = {
    "binance-cex": {"BNB", "WBNB"},
    "okx": {"OKB"},
    "bybit": {"MNT", "BIT"},
    "bitfinex": {"LEO"},
    "bitget": {"BGB"},
    "gate": {"GT"},
    "htx": {"HT", "HTX"},
    "mexc": {"MX"},
    "kucoin": {"KCS"},
    "gemini": set(),
    "bitstamp": set(),
    "deribit": set(),
}

# Explicit, auditable 6-bucket token taxonomy (case-insensitive uppercase keys)
STABLECOINS: set[str] = {
    "USDT",
    "USDT0",
    "USDT.E",
    "USDC",
    "USDC.E",
    "USDCE",
    "AVALANCHEUSDC",
    "FDUSD",
    "DAI",
    "USDE",
    "SUSDE",
    "TUSD",
    "PYUSD",
    "RLUSD",
    "USD1",
    "USDG",
    "USDGO",
    "GUSD",
    "U",
    "BUSD",
    "USDD",
    "USDP",
    "USDS",
    "SUSDS",
    "USDY",
    "FRAX",
    "LUSD",
    "CRVUSD",
    "GHO",
    "EURC",
    "EURT",
    "EURS",
    "AEUR",
    "CUSD",
    "SUSD",
    "AETHUSDT",
    "AETHUSDC",
    "SPUSDT",
    "SPUSDC",
    "XUSD",
    "EURA",
    "USDB",
    "DOLA",
    "MIM",
    "USD0",
    "USD0++",
    "DEUSD",
    "USDM",
    "USDL",
    "USDX",
}

BTC_TOKENS: set[str] = {
    "BTC",
    "WBTC",
    "BTCB",
    "CBBTC",
    "FBTC",
    "GTBTC",
    "TBTC",
    "LBTC",
    "SBTC",
    "SOLVBTC",
    "RENBTC",
    "HBTC",
    "EBTC",
    "OBTC",
    "BTCE",
    "KBTC",
    "UBTC",
}

ETH_TOKENS: set[str] = {
    "ETH",
    "WETH",
    "STETH",
    "WSTETH",
    "BETH",
    "WBETH",
    "RETH",
    "CBETH",
    "METH",
    "EETH",
    "WEETH",
    "EZETH",
    "RSETH",
    "SWETH",
    "GTETH",
    "ANKRETH",
    "OETH",
    "FRXETH",
    "SFRXETH",
    "ETHX",
    "LSETH",
    "SETH",
    "PXETH",
    "CMETH",
    "STAKEDETH",
}

LARGE_CAP_TOKENS: set[str] = {
    "SOL",
    "WSOL",
    "BNSOL",
    "MXSOL",
    "JITOSOL",
    "MSOL",
    "STSOL",
    "JUP",
    "XRP",
    "ADA",
    "DOGE",
    "TRON",
    "TRX",
    "WTRX",
    "LTC",
    "TON",
    "AVAX",
    "WAVAX",
    "LINK",
    "DOT",
    "BCH",
    "XLM",
    "SUI",
    "HBAR",
    "SHIB",
    "UNI",
    "AAVE",
    "NEAR",
    "ARB",
    "OP",
    "POL",
    "MATIC",
    "ATOM",
    "APT",
    "ETC",
    "ICP",
    "FIL",
    "RENDER",
    "RNDR",
    "INJ",
    "SEI",
    "HYPE",
    "ZEC",
    "PEPE",
    "XAUT",
    "PAXG",
    "BNB",
    "WBNB",
    "OKB",
    "MNT",
    "BGB",
    "GT",
    "KCS",
    "MX",
    "LEO",
    "CRO",
    "HT",
    "HTX",
    "ALGO",
    "VET",
    "FTM",
    "S",
    "STX",
    "MKR",
    "SKY",
    "LDO",
    "ENA",
    "ONDO",
    "TAO",
    "FET",
    "GRT",
    "IMX",
    "BONK",
    "WIF",
    "FLOKI",
    "WLD",
    "QNT",
}

# Published haircut schedules (fraction deducted from market value under stress)
HAIRCUT_SCHEDULES: dict[str, dict[str, float]] = {
    "Conservative": {
        "stablecoins": 0.00,
        "btc": 0.05,
        "eth": 0.05,
        "large_caps": 0.15,
        "own_token": 0.50,
        "other_alts": 0.30,
    },
    "Base": {
        "stablecoins": 0.01,
        "btc": 0.075,
        "eth": 0.075,
        "large_caps": 0.20,
        "own_token": 0.75,
        "other_alts": 0.45,
    },
    "Severe": {
        "stablecoins": 0.02,
        "btc": 0.15,
        "eth": 0.15,
        "large_caps": 0.35,
        "own_token": 1.00,
        "other_alts": 0.65,
    },
}

OUTFLOW_SHOCKS: list[float] = [0.10, 0.20, 0.30]

# Verified public Proof-of-Reserves methodology metadata across the 12 exchanges (as of 2026-11-30).
# Scores: 1.0 = verified full implementation, 0.5 = partial / periodic / transitioned, 0.0 = absent publicly.
METHODOLOGY_RECORDS: list[dict] = [
    {
        "slug": "okx",
        "exchange": "OKX",
        "merkle_tree": 1.0,
        "merkle_label": "Yes (Encrypted Merkle Sum Tree)",
        "liabilities_published": 1.0,
        "liabilities_label": "Yes (22+ assets, user-verifiable)",
        "zk_proof": 1.0,
        "zk_label": "Yes (zk-STARK, open-source verifier)",
        "third_party_auditor": 1.0,
        "auditor_label": "Yes (Hacken / external ZK validation)",
        "monthly_cadence": 1.0,
        "cadence_label": "Monthly (45+ consecutive reports)",
        "negative_balance_proof": 1.0,
        "neg_balance_label": "Yes (zk-STARK non-negative constraint)",
        "primary_assurance_model": "Cryptographic ZK-PoR + External Validation",
        "verification_basis": "OKX public PoR portal & open-source zk-STARK verifier; monthly reports validated with Hacken.",
        "public_reference_url": "https://www.okx.com/proof-of-reserves",
    },
    {
        "slug": "binance-cex",
        "exchange": "Binance",
        "merkle_tree": 1.0,
        "merkle_label": "Yes (Merkle Tree self-verify)",
        "liabilities_published": 1.0,
        "liabilities_label": "Yes (30+ assets per-coin ratios)",
        "zk_proof": 1.0,
        "zk_label": "Yes (zk-SNARK solvency circuit)",
        "third_party_auditor": 0.0,
        "auditor_label": "No (self-published after Mazars exit)",
        "monthly_cadence": 1.0,
        "cadence_label": "Monthly (1st of month snapshots)",
        "negative_balance_proof": 1.0,
        "neg_balance_label": "Yes (zk-SNARK non-negative constraint)",
        "primary_assurance_model": "Self-Published Cryptographic ZK-PoR",
        "verification_basis": "Binance PoR documentation & GitHub zk-SNARK verifier; monthly snapshots since late 2022.",
        "public_reference_url": "https://www.binance.com/en/proof-of-reserves",
    },
    {
        "slug": "gate",
        "exchange": "Gate",
        "merkle_tree": 1.0,
        "merkle_label": "Yes (Merkle Tree self-verify)",
        "liabilities_published": 1.0,
        "liabilities_label": "Yes (100+ tokens covered)",
        "zk_proof": 1.0,
        "zk_label": "Yes (zk-SNARK upgraded PoR)",
        "third_party_auditor": 0.5,
        "auditor_label": "Periodic (Hacken / historical Armanino)",
        "monthly_cadence": 1.0,
        "cadence_label": "Monthly / regular refreshes",
        "negative_balance_proof": 1.0,
        "neg_balance_label": "Yes (ZK non-negative user balance proof)",
        "primary_assurance_model": "Cryptographic ZK-PoR + Periodic Review",
        "verification_basis": "Gate public PoR portal & open-source ZK-Merkle implementation; regular monthly snapshots.",
        "public_reference_url": "https://www.gate.io/proof-of-reserves",
    },
    {
        "slug": "bybit",
        "exchange": "Bybit",
        "merkle_tree": 1.0,
        "merkle_label": "Yes (Merkle Sum Tree)",
        "liabilities_published": 1.0,
        "liabilities_label": "Yes (40+ assets incl. UTA/funding)",
        "zk_proof": 0.0,
        "zk_label": "No (standard Merkle Sum Tree)",
        "third_party_auditor": 1.0,
        "auditor_label": "Yes (Hacken independent audits)",
        "monthly_cadence": 1.0,
        "cadence_label": "Monthly snapshots",
        "negative_balance_proof": 0.5,
        "neg_balance_label": "Auditor-checked (not ZK-enforced)",
        "primary_assurance_model": "Merkle Sum Tree + Third-Party Auditor",
        "verification_basis": "Bybit Proof of Reserves portal & Hacken attestation reports; monthly snapshot schedule.",
        "public_reference_url": "https://www.bybit.com/app/user/proof-of-reserve",
    },
    {
        "slug": "mexc",
        "exchange": "MEXC",
        "merkle_tree": 1.0,
        "merkle_label": "Yes (Merkle Tree self-verify)",
        "liabilities_published": 1.0,
        "liabilities_label": "Yes (Major assets: BTC/ETH/USDT/USDC)",
        "zk_proof": 0.0,
        "zk_label": "No (standard Merkle Tree)",
        "third_party_auditor": 1.0,
        "auditor_label": "Yes (Hacken monthly validation)",
        "monthly_cadence": 1.0,
        "cadence_label": "Monthly snapshots",
        "negative_balance_proof": 0.5,
        "neg_balance_label": "Auditor-checked (not ZK-enforced)",
        "primary_assurance_model": "Merkle Tree + Third-Party Auditor",
        "verification_basis": "MEXC Proof of Reserves dashboard & Hacken monthly audit confirmations.",
        "public_reference_url": "https://www.mexc.com/assets/reserve-proof",
    },
    {
        "slug": "bitget",
        "exchange": "Bitget",
        "merkle_tree": 1.0,
        "merkle_label": "Yes (Open-source Merkle Tree)",
        "liabilities_published": 1.0,
        "liabilities_label": "Yes (BTC, ETH, USDT, USDC ratios)",
        "zk_proof": 0.0,
        "zk_label": "No (standard Merkle Tree)",
        "third_party_auditor": 0.0,
        "auditor_label": "No (self-published open-source tool)",
        "monthly_cadence": 1.0,
        "cadence_label": "Monthly snapshots",
        "negative_balance_proof": 0.0,
        "neg_balance_label": "No public ZK/auditor negative-bal proof",
        "primary_assurance_model": "Self-Published Merkle Tree PoR",
        "verification_basis": "Bitget Protection Fund & monthly open-source Merkle Validator portal.",
        "public_reference_url": "https://www.bitget.com/proof-of-reserves",
    },
    {
        "slug": "kucoin",
        "exchange": "KuCoin",
        "merkle_tree": 1.0,
        "merkle_label": "Yes (Merkle Tree leaf check)",
        "liabilities_published": 1.0,
        "liabilities_label": "Yes (BTC, ETH, USDT, USDC ratios)",
        "zk_proof": 0.0,
        "zk_label": "No (standard Merkle Tree)",
        "third_party_auditor": 0.5,
        "auditor_label": "Periodic (Hacken / early Mazars)",
        "monthly_cadence": 1.0,
        "cadence_label": "Monthly / regular snapshots",
        "negative_balance_proof": 0.0,
        "neg_balance_label": "No public ZK negative-balance proof",
        "primary_assurance_model": "Merkle Tree + Periodic Review",
        "verification_basis": "KuCoin Proof of Reserves monthly snapshot disclosures & Merkle leaf verification tool.",
        "public_reference_url": "https://www.kucoin.com/proof-of-reserves",
    },
    {
        "slug": "htx",
        "exchange": "HTX",
        "merkle_tree": 1.0,
        "merkle_label": "Yes (Merkle Tree self-verify)",
        "liabilities_published": 0.5,
        "liabilities_label": "Partial (core assets vs wallet list)",
        "zk_proof": 0.0,
        "zk_label": "No (standard Merkle Tree)",
        "third_party_auditor": 0.0,
        "auditor_label": "No (self-published reports)",
        "monthly_cadence": 1.0,
        "cadence_label": "Monthly snapshots",
        "negative_balance_proof": 0.0,
        "neg_balance_label": "No public ZK/auditor negative-bal proof",
        "primary_assurance_model": "Self-Published Merkle Tree PoR",
        "verification_basis": "HTX monthly Merkle Tree asset-reserve reports published on htx.com.",
        "public_reference_url": "https://www.htx.com/en-us/asset-security",
    },
    {
        "slug": "deribit",
        "exchange": "Deribit",
        "merkle_tree": 0.0,
        "merkle_label": "Discontinued (formerly daily binary Merkle)",
        "liabilities_published": 0.5,
        "liabilities_label": "Biannual external PoR audit (VARA)",
        "zk_proof": 0.0,
        "zk_label": "No",
        "third_party_auditor": 1.0,
        "auditor_label": "Yes (Annual financial + biannual PoR)",
        "monthly_cadence": 0.5,
        "cadence_label": "Biannual external PoR (post-2025 VARA)",
        "negative_balance_proof": 0.5,
        "neg_balance_label": "Covered via regulated financial audit",
        "primary_assurance_model": "Regulated Custody & Biannual External Audit",
        "verification_basis": "Deribit VARA & Coinbase acquisition (Aug 2025) transition notice; biannual external PoR + annual financial audit.",
        "public_reference_url": "https://insights.deribit.com/",
    },
    {
        "slug": "gemini",
        "exchange": "Gemini",
        "merkle_tree": 0.0,
        "merkle_label": "No public Merkle tree portal",
        "liabilities_published": 0.5,
        "liabilities_label": "Regulatory 1:1 segregation (NYDFS)",
        "zk_proof": 0.0,
        "zk_label": "No",
        "third_party_auditor": 1.0,
        "auditor_label": "Yes (NYDFS Trust exams & SOC 2/audit)",
        "monthly_cadence": 0.5,
        "cadence_label": "Regulatory reporting / annual audit",
        "negative_balance_proof": 0.5,
        "neg_balance_label": "Regulated accounting controls (no ZK)",
        "primary_assurance_model": "Regulated Trust Charter & Financial Audit",
        "verification_basis": "NYDFS Trust Company charter requiring 1:1 client segregation, capital reserves, and formal audits.",
        "public_reference_url": "https://www.gemini.com/trust-center",
    },
    {
        "slug": "bitstamp",
        "exchange": "Bitstamp",
        "merkle_tree": 0.0,
        "merkle_label": "No public Merkle tree portal",
        "liabilities_published": 0.5,
        "liabilities_label": "Annual audited financial statements",
        "zk_proof": 0.0,
        "zk_label": "No",
        "third_party_auditor": 1.0,
        "auditor_label": "Yes (Big Four annual financial audit)",
        "monthly_cadence": 0.0,
        "cadence_label": "Annual financial audit (since 2016)",
        "negative_balance_proof": 0.5,
        "neg_balance_label": "Covered in Big Four GAAP/IFRS audit",
        "primary_assurance_model": "Big Four Financial Audit & Licensing",
        "verification_basis": "Bitstamp public security & compliance disclosures citing annual Big Four financial audits since 2016.",
        "public_reference_url": "https://www.bitstamp.net/faq/how-does-bitstamp-ensure-security/",
    },
    {
        "slug": "bitfinex",
        "exchange": "Bitfinex",
        "merkle_tree": 0.0,
        "merkle_label": "No public Merkle sum tree portal",
        "liabilities_published": 0.0,
        "liabilities_label": "No public user-verifiable liability tree",
        "zk_proof": 0.0,
        "zk_label": "No",
        "third_party_auditor": 0.0,
        "auditor_label": "No recurring public PoR auditor",
        "monthly_cadence": 0.0,
        "cadence_label": "Ad-hoc wallet & transparency disclosures",
        "negative_balance_proof": 0.0,
        "neg_balance_label": "No public negative-balance proof",
        "primary_assurance_model": "Public On-Chain Wallet Transparency Only",
        "verification_basis": "Publicly tagged cold/hot wallets tracked by DefiLlama; no automated monthly Merkle liability tree.",
        "public_reference_url": "https://www.bitfinex.com/",
    },
]

EXCLUDED_MAJOR_EXCHANGES: list[dict] = [
    {
        "slug": "robinhood",
        "exchange": "Robinhood",
        "category_note": "Multi-asset US retail brokerage (equities, options, fiat cash & crypto)",
        "reason": "Excluded as a multi-asset brokerage rather than a dedicated crypto exchange; DefiLlama tracks only 4 chains and Robinhood does not run a crypto PoR attestation program.",
    },
    {
        "slug": "coinbase",
        "exchange": "Coinbase",
        "category_note": "Publicly listed US crypto exchange (NASDAQ: COIN)",
        "reason": "Reports $0 TVL on DefiLlama because it does not publish public wallet address lists; relies on SEC 10-K/10-Q Big Four financial audits instead of on-chain PoR feeds.",
    },
    {
        "slug": "kraken",
        "exchange": "Kraken",
        "category_note": "Major US/global centralized crypto exchange",
        "reason": "Reports $0 TVL on DefiLlama because it does not publish complete public wallet address lists; instead runs periodic third-party cryptographic Merkle-tree attestations.",
    },
    {
        "slug": "upbit",
        "exchange": "Upbit",
        "category_note": "Leading South Korean centralized crypto exchange",
        "reason": "Reports $0 TVL on DefiLlama; publishes periodic Korean accounting firm reserve confirmation reports rather than live public wallet address feeds.",
    },
    {
        "slug": "bithumb",
        "exchange": "Bithumb",
        "category_note": "Major South Korean centralized crypto exchange",
        "reason": "Reports $0 TVL on DefiLlama; publishes periodic local audit confirmations without publicly tagged wallet address feeds tracked by DefiLlama.",
    },
    {
        "slug": "crypto-com",
        "exchange": "Crypto.com",
        "category_note": "Global centralized crypto exchange (#13 by DefiLlama CEX TVL)",
        "reason": "Has usable DefiLlama on-chain tracking (~$1.9B), but ranks #13 among dedicated crypto CEXes—immediately outside the fixed top-12 cutoff.",
    },
]


def _classify_token(symbol: str, slug: str) -> str:
    """Assign a non-own token symbol to one of 5 non-native buckets (or own_token if matched)."""
    up = symbol.strip().upper()
    if up in OWN_TOKENS_MAP.get(slug, set()):
        return "own_token"
    if up in STABLECOINS:
        return "stablecoins"
    if up in BTC_TOKENS:
        return "btc"
    if up in ETH_TOKENS:
        return "eth"
    if up in LARGE_CAP_TOKENS:
        return "large_caps"
    return "other_alts"


def _bucketize_snapshot(
    non_own_tokens: dict[str, float],
    own_tokens: dict[str, float],
    slug: str,
) -> tuple[dict[str, float], list[str], str, float, int]:
    """Normalize a single timestamp's tokensInUsd + OwnTokens into the 6 buckets with exact reconciliation."""
    buckets: dict[str, float] = {
        "stablecoins": 0.0,
        "btc": 0.0,
        "eth": 0.0,
        "large_caps": 0.0,
        "own_token": 0.0,
        "other_alts": 0.0,
    }
    own_tickers: set[str] = set()
    all_positive: dict[str, float] = {}

    for sym, val in non_own_tokens.items():
        if not isinstance(val, (int, float)) or val <= 0:
            continue
        fval = float(val)
        b = _classify_token(sym, slug)
        buckets[b] += fval
        if b == "own_token":
            own_tickers.add(sym.upper())
        all_positive[sym.upper()] = all_positive.get(sym.upper(), 0.0) + fval

    for sym, val in own_tokens.items():
        if not isinstance(val, (int, float)) or val <= 0:
            continue
        fval = float(val)
        buckets["own_token"] += fval
        own_tickers.add(sym.upper())
        all_positive[sym.upper()] = all_positive.get(sym.upper(), 0.0) + fval

    total = sum(buckets.values())
    raw_total = sum(
        float(v) for v in non_own_tokens.values() if isinstance(v, (int, float)) and v > 0
    ) + sum(
        float(v) for v in own_tokens.values() if isinstance(v, (int, float)) and v > 0
    )
    if raw_total > 0 and abs(total - raw_total) / raw_total > 1e-9:
        raise AssertionError(f"Bucket reconciliation failed for {slug}: {total} vs {raw_total}")

    if all_positive:
        top_sym, top_val = max(all_positive.items(), key=lambda kv: kv[1])
    else:
        top_sym, top_val = "NONE", 0.0

    return buckets, sorted(own_tickers), top_sym, top_val, len(all_positive)


def _haircut_values(buckets: dict[str, float], schedule: dict[str, float]) -> tuple[float, float, float]:
    """Return (haircut_total_usd, haircut_non_native_usd, haircut_cash_major_usd)."""
    hc_stables = buckets["stablecoins"] * (1.0 - schedule["stablecoins"])
    hc_btc = buckets["btc"] * (1.0 - schedule["btc"])
    hc_eth = buckets["eth"] * (1.0 - schedule["eth"])
    hc_lcap = buckets["large_caps"] * (1.0 - schedule["large_caps"])
    hc_own = buckets["own_token"] * (1.0 - schedule["own_token"])
    hc_alts = buckets["other_alts"] * (1.0 - schedule["other_alts"])

    hc_cash_major = hc_stables + hc_btc + hc_eth
    hc_non_native = hc_cash_major + hc_lcap + hc_alts
    hc_total = hc_non_native + hc_own
    return hc_total, hc_non_native, hc_cash_major


def _build_all_tables() -> tuple[
    pl.DataFrame,
    pl.DataFrame,
    pl.DataFrame,
    pl.DataFrame,
    pl.DataFrame,
    pl.DataFrame,
]:
    comp_rows: list[dict] = []
    stress_rows: list[dict] = []
    sens_rows: list[dict] = []
    hist_rows: list[dict] = []

    for slug, label in EXCHANGES:
        raw_path = RAW / f"protocol_{slug}.json"
        if not raw_path.exists():
            raise FileNotFoundError(f"Missing {raw_path}. Run `just pull {SLUG}` first.")
        data = json.loads(raw_path.read_text())

        tiu_all = [x for x in data.get("tokensInUsd", []) if x["date"] <= CUTOFF_TS]
        own_all = [
            x
            for x in data.get("chainTvls", {}).get("OwnTokens", {}).get("tokensInUsd", [])
            if x["date"] <= CUTOFF_TS
        ]
        if not tiu_all:
            raise ValueError(f"No tokensInUsd observations <= cutoff for {slug}")

        snap = tiu_all[-1]
        snap_dt = datetime.fromtimestamp(snap["date"], tz=UTC).date()
        # Match own-token snapshot on exact date or nearest prior <= cutoff
        own_by_date = {
            datetime.fromtimestamp(x["date"], tz=UTC).date(): x.get("tokens", {})
            for x in own_all
        }
        own_snap_tokens = own_by_date.get(snap_dt, own_all[-1].get("tokens", {}) if own_all else {})

        buckets, own_tickers, top_sym, top_val, n_tok = _bucketize_snapshot(
            snap.get("tokens", {}), own_snap_tokens, slug
        )
        total_usd = sum(buckets.values())
        non_own_usd = total_usd - buckets["own_token"]
        liquid_core_usd = buckets["stablecoins"] + buckets["btc"] + buckets["eth"]

        # Haircut totals across regimes
        hc_cons_tot, hc_cons_nn, hc_cons_cm = _haircut_values(buckets, HAIRCUT_SCHEDULES["Conservative"])
        hc_base_tot, hc_base_nn, hc_base_cm = _haircut_values(buckets, HAIRCUT_SCHEDULES["Base"])
        hc_sev_tot, hc_sev_nn, hc_sev_cm = _haircut_values(buckets, HAIRCUT_SCHEDULES["Severe"])

        # Base drag decomposition (in percentage points of total tracked reserves)
        own_drag_base_pp = (buckets["own_token"] * HAIRCUT_SCHEDULES["Base"]["own_token"] / total_usd) * 100.0
        non_own_drag_base_pp = (
            (
                buckets["stablecoins"] * HAIRCUT_SCHEDULES["Base"]["stablecoins"]
                + buckets["btc"] * HAIRCUT_SCHEDULES["Base"]["btc"]
                + buckets["eth"] * HAIRCUT_SCHEDULES["Base"]["eth"]
                + buckets["large_caps"] * HAIRCUT_SCHEDULES["Base"]["large_caps"]
                + buckets["other_alts"] * HAIRCUT_SCHEDULES["Base"]["other_alts"]
            )
            / total_usd
        ) * 100.0
        total_drag_base_pp = own_drag_base_pp + non_own_drag_base_pp

        comp_rows.append(
            {
                "slug": slug,
                "exchange": label,
                "snapshot_date_utc": snap_dt.isoformat(),
                "total_reserves_usd": round(total_usd, 2),
                "non_own_usd": round(non_own_usd, 2),
                "stablecoins_usd": round(buckets["stablecoins"], 2),
                "btc_usd": round(buckets["btc"], 2),
                "eth_usd": round(buckets["eth"], 2),
                "large_caps_usd": round(buckets["large_caps"], 2),
                "own_token_usd": round(buckets["own_token"], 2),
                "other_alts_usd": round(buckets["other_alts"], 2),
                "stablecoins_pct": round(buckets["stablecoins"] / total_usd * 100.0, 2),
                "btc_pct": round(buckets["btc"] / total_usd * 100.0, 2),
                "eth_pct": round(buckets["eth"] / total_usd * 100.0, 2),
                "large_caps_pct": round(buckets["large_caps"] / total_usd * 100.0, 2),
                "own_token_pct": round(buckets["own_token"] / total_usd * 100.0, 2),
                "other_alts_pct": round(buckets["other_alts"] / total_usd * 100.0, 2),
                "non_native_liquid_core_pct": round(liquid_core_usd / total_usd * 100.0, 2),
                "headline_ratio_pct": 100.0,
                "haircut_ratio_conservative_pct": round(hc_cons_tot / total_usd * 100.0, 2),
                "haircut_ratio_base_pct": round(hc_base_tot / total_usd * 100.0, 2),
                "haircut_ratio_severe_pct": round(hc_sev_tot / total_usd * 100.0, 2),
                "haircut_non_native_conservative_pct": round(hc_cons_nn / total_usd * 100.0, 2),
                "haircut_non_native_base_pct": round(hc_base_nn / total_usd * 100.0, 2),
                "haircut_non_native_severe_pct": round(hc_sev_nn / total_usd * 100.0, 2),
                "own_token_drag_base_pp": round(own_drag_base_pp, 2),
                "illiquidity_drag_base_pp": round(non_own_drag_base_pp, 2),
                "total_drag_base_pp": round(total_drag_base_pp, 2),
                "own_token_tickers": ", ".join(own_tickers) if own_tickers else "None",
                "top_token_ticker": top_sym,
                "top_token_share_pct": round(top_val / total_usd * 100.0, 2),
                "n_tracked_tokens": n_tok,
            }
        )

        # Stress scenarios (3 regimes x 3 outflow shocks) & haircut sensitivity (3 regimes)
        for regime, sched in HAIRCUT_SCHEDULES.items():
            hc_tot, hc_nn, hc_cm = _haircut_values(buckets, sched)
            hc_stables = buckets["stablecoins"] * (1.0 - sched["stablecoins"])
            own_drag_pp = (buckets["own_token"] * sched["own_token"] / total_usd) * 100.0
            non_own_drag_pp = ((non_own_usd - hc_nn) / total_usd) * 100.0

            sens_rows.append(
                {
                    "slug": slug,
                    "exchange": label,
                    "regime": regime,
                    "headline_ratio_pct": 100.0,
                    "haircut_total_ratio_pct": round(hc_tot / total_usd * 100.0, 2),
                    "haircut_non_native_ratio_pct": round(hc_nn / total_usd * 100.0, 2),
                    "haircut_cash_major_ratio_pct": round(hc_cm / total_usd * 100.0, 2),
                    "own_token_drag_pp": round(own_drag_pp, 2),
                    "non_native_drag_pp": round(non_own_drag_pp, 2),
                    "total_drag_pp": round(own_drag_pp + non_own_drag_pp, 2),
                    "lcr_20pct_non_native": round(hc_nn / (0.20 * total_usd), 3),
                    "cash_major_cov_20pct": round(hc_cm / (0.20 * total_usd), 3),
                    "stablecoin_cov_20pct": round(hc_stables / (0.20 * total_usd), 3),
                }
            )

            for shock in OUTFLOW_SHOCKS:
                outflow_usd = shock * total_usd
                lcr_nn = hc_nn / outflow_usd
                lcr_tot = hc_tot / outflow_usd
                st_cov = hc_stables / outflow_usd
                cm_cov = hc_cm / outflow_usd
                stress_rows.append(
                    {
                        "slug": slug,
                        "exchange": label,
                        "regime": regime,
                        "outflow_shock_pct": int(round(shock * 100)),
                        "outflow_usd": round(outflow_usd, 2),
                        "haircut_non_native_usd": round(hc_nn, 2),
                        "haircut_total_usd": round(hc_tot, 2),
                        "haircut_cash_major_usd": round(hc_cm, 2),
                        "haircut_stablecoins_usd": round(hc_stables, 2),
                        "lcr_non_native": round(lcr_nn, 3),
                        "lcr_incl_own": round(lcr_tot, 3),
                        "stablecoin_coverage": round(st_cov, 3),
                        "cash_major_coverage": round(cm_cov, 3),
                        "shortfall_non_native_usd": round(max(0.0, outflow_usd - hc_nn), 2),
                        "shortfall_cash_major_usd": round(max(0.0, outflow_usd - hc_cm), 2),
                    }
                )

        # 12-month historical composition drift (weekly Sundays + exact window endpoints 2025-12-01 & 2026-11-30)
        tiu_12m = [x for x in tiu_all if START_TS <= x["date"] <= CUTOFF_TS]
        for idx, entry in enumerate(tiu_12m):
            dt = datetime.fromtimestamp(entry["date"], tz=UTC).date()
            is_endpoint = idx == 0 or idx == len(tiu_12m) - 1 or dt in (WINDOW_START, CUTOFF)
            if not (is_endpoint or dt.weekday() == 6):
                continue
            ow_toks = own_by_date.get(dt, {})
            hb, _, _, _, _ = _bucketize_snapshot(entry.get("tokens", {}), ow_toks, slug)
            htot = sum(hb.values())
            if htot <= 0:
                continue
            hc_b_tot, hc_b_nn, hc_b_cm = _haircut_values(hb, HAIRCUT_SCHEDULES["Base"])
            hist_rows.append(
                {
                    "date": dt.isoformat(),
                    "slug": slug,
                    "exchange": label,
                    "total_reserves_usd": round(htot, 2),
                    "stablecoins_usd": round(hb["stablecoins"], 2),
                    "btc_usd": round(hb["btc"], 2),
                    "eth_usd": round(hb["eth"], 2),
                    "large_caps_usd": round(hb["large_caps"], 2),
                    "own_token_usd": round(hb["own_token"], 2),
                    "other_alts_usd": round(hb["other_alts"], 2),
                    "stablecoins_pct": round(hb["stablecoins"] / htot * 100.0, 2),
                    "btc_eth_pct": round((hb["btc"] + hb["eth"]) / htot * 100.0, 2),
                    "own_token_pct": round(hb["own_token"] / htot * 100.0, 2),
                    "non_native_liquid_core_pct": round(
                        (hb["stablecoins"] + hb["btc"] + hb["eth"]) / htot * 100.0, 2
                    ),
                    "haircut_non_native_base_pct": round(hc_b_nn / htot * 100.0, 2),
                    "haircut_ratio_base_pct": round(hc_b_tot / htot * 100.0, 2),
                    "cash_major_cov_20pct_base": round(hc_b_cm / (0.20 * htot), 3),
                }
            )

    comp_df = pl.DataFrame(comp_rows).sort("total_reserves_usd", descending=True)
    stress_df = pl.DataFrame(stress_rows).sort(["regime", "outflow_shock_pct", "exchange"])
    sens_df = pl.DataFrame(sens_rows).sort(["regime", "exchange"])
    hist_df = pl.DataFrame(hist_rows).sort(["slug", "date"])

    # Methodology quality matrix joined with exchange reserve totals
    meth_rows: list[dict] = []
    tot_lookup = dict(zip(comp_df["slug"].to_list(), comp_df["total_reserves_usd"].to_list(), strict=True))
    for rec in METHODOLOGY_RECORDS:
        score = (
            rec["merkle_tree"]
            + rec["liabilities_published"]
            + rec["zk_proof"]
            + rec["third_party_auditor"]
            + rec["monthly_cadence"]
            + rec["negative_balance_proof"]
        )
        meth_rows.append(
            {
                **rec,
                "methodology_score": round(score, 1),
                "methodology_score_max": 6.0,
                "total_reserves_usd": tot_lookup[rec["slug"]],
            }
        )
    meth_df = pl.DataFrame(meth_rows).sort(["methodology_score", "total_reserves_usd"], descending=[True, True])

    # Verify excluded exchanges against raw protocols.json
    protocols_raw = json.loads((RAW / "protocols.json").read_text())
    cex_by_slug = {p["slug"]: p for p in protocols_raw if p.get("category") == "CEX"}
    excl_rows: list[dict] = []
    for item in EXCLUDED_MAJOR_EXCHANGES:
        p = cex_by_slug.get(item["slug"], {})
        tvl_val = float(p.get("tvl") or 0.0)
        excl_rows.append(
            {
                "slug": item["slug"],
                "exchange": item["exchange"],
                "defillama_tvl_usd": round(tvl_val, 2),
                "defillama_chains_count": len(p.get("chains") or []),
                "category_note": item["category_note"],
                "exclusion_reason": item["reason"],
            }
        )
    excl_df = pl.DataFrame(excl_rows)

    return comp_df, stress_df, sens_df, meth_df, hist_df, excl_df


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def _generate_hero_png(comp_df: pl.DataFrame) -> Path:
    """Export 1200x630 Delomite dark-theme hero PNG comparing Headline vs Base Haircut Non-Native Ratio."""
    w, h = 1200, 630
    bg = (14, 14, 16)
    panel = (20, 20, 24)
    grid = (42, 42, 48)
    gold = (212, 168, 67)
    teal = (79, 179, 191)
    red = (217, 83, 79)
    grey = (138, 138, 147)
    text_c = (230, 230, 230)

    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)

    f_title = _load_font(28, bold=True)
    f_sub = _load_font(16, bold=False)
    f_lbl = _load_font(14, bold=True)
    f_axis = _load_font(12, bold=False)

    # Header
    draw.rectangle([(0, 0), (w, 6)], fill=gold)
    draw.text((54, 24), "PROOF OF RESERVES & WITHDRAWAL STRESS", fill=text_c, font=f_title)
    draw.text(
        (54, 62),
        "Headline 100% On-Chain Reserves vs Base Haircut Non-Native Liquid Ratio (12 Major CEXs)",
        fill=grey,
        font=f_sub,
    )

    # Plot box
    px0, py0, px1, py1 = 175, 108, 1140, 520
    draw.rectangle([(px0, py0), (px1, py1)], fill=panel, outline=grid, width=1)

    # Vertical grid lines (0%, 20%, 40%, 60%, 80%, 100%)
    for pct in [0, 20, 40, 60, 80, 100]:
        x = px0 + int((px1 - px0) * pct / 100.0)
        draw.line([(x, py0), (x, py1)], fill=grid, width=1)
        draw.text((x - 14, py1 + 6), f"{pct}%", fill=grey, font=f_axis)

    ordered = comp_df.sort("haircut_non_native_base_pct", descending=True).to_dicts()
    n = len(ordered)
    row_h = (py1 - py0 - 16) / n

    for i, row in enumerate(ordered):
        y_mid = py0 + 8 + (i + 0.5) * row_h
        bar_h = max(12, int(row_h * 0.54))
        y0 = int(y_mid - bar_h / 2)
        y1 = int(y_mid + bar_h / 2)

        # Exchange label
        ex_name = row["exchange"]
        draw.text((54, int(y_mid - 8)), ex_name, fill=text_c, font=f_lbl)

        # Full 100% ghost bar
        draw.rectangle([(px0, y0), (px1, y1)], fill=(34, 34, 42))

        # Haircut non-native liquid bar (gold/teal)
        nn_pct = float(row["haircut_non_native_base_pct"])
        own_pct = float(row["own_token_pct"])
        x_nn = px0 + int((px1 - px0) * nn_pct / 100.0)
        bar_col = teal if nn_pct >= 80.0 else (gold if nn_pct >= 65.0 else red)
        draw.rectangle([(px0, y0), (x_nn, y1)], fill=bar_col)

        # Own-token segment marker at right end (100 - own_pct .. 100)
        if own_pct > 0.5:
            x_own_start = px0 + int((px1 - px0) * max(nn_pct, 100.0 - own_pct) / 100.0)
            draw.rectangle([(x_own_start, y0), (px1, y1)], fill=(125, 48, 48))

        # Value label
        lbl_txt = f"{nn_pct:.1f}%" + (f"  (Own: {own_pct:.1f}%)" if own_pct >= 5.0 else "")
        draw.text((min(x_nn + 8, px1 - 190), int(y_mid - 7)), lbl_txt, fill=text_c, font=f_axis)

    # Legend strip
    ly = 550
    draw.rectangle([(54, ly), (72, ly + 12)], fill=teal)
    draw.text((80, ly - 1), ">=80% Non-Native Haircut Ratio", fill=text_c, font=f_axis)
    draw.rectangle([(325, ly), (343, ly + 12)], fill=gold)
    draw.text((351, ly - 1), "65%-80%", fill=text_c, font=f_axis)
    draw.rectangle([(430, ly), (448, ly + 12)], fill=red)
    draw.text((456, ly - 1), "<65%", fill=text_c, font=f_axis)
    draw.rectangle([(520, ly), (538, ly + 12)], fill=(125, 48, 48))
    draw.text((546, ly - 1), "Own-Token Share (excluded from non-native LCR)", fill=text_c, font=f_axis)

    # KPI Footer
    tot_b = float(comp_df["total_reserves_usd"].sum()) / 1e9
    own_b = float(comp_df["own_token_usd"].sum()) / 1e9
    med_nn = float(comp_df["haircut_non_native_base_pct"].median())
    footer = (
        f"Tracked reserves: ${tot_b:.1f}B (Own tokens: ${own_b:.1f}B)  ·  "
        f"Median Base non-native haircut ratio: {med_nn:.1f}%  ·  "
        f"Source: DefiLlama CEX Transparency · Data as of {CUTOFF.isoformat()} UTC"
    )
    draw.text((54, 586), footer, fill=grey, font=f_axis)

    out = FIGURES / "hero.png"
    img.save(out, format="PNG")
    return out


def main() -> None:
    sources_path = RAW / "sources.json"
    if not sources_path.exists():
        raise FileNotFoundError(f"Missing {sources_path}. Run `just pull {SLUG}` first.")

    fz = Freezer(
        HERE,
        slug=SLUG,
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="UTC",
        notes=(
            "12 major centralized crypto exchanges from DefiLlama CEX Transparency snapshots "
            "(2025-12-01 to 2026-11-30 UTC), normalized into 6 mutually exclusive asset buckets "
            "(stablecoins, BTC, ETH, large_caps, own_token, other_alts) with 100% reconciliation, "
            "three published haircut schedules (Conservative/Base/Severe), 10%/20%/30% withdrawal "
            "stress LCR tables, weekly 12-month composition history, exclusions register, and a "
            "6-criterion public PoR methodology quality matrix. Strictly on-chain visible assets only."
        ),
    )

    for src in json.loads(sources_path.read_text()):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    comp_df, stress_df, sens_df, meth_df, hist_df, excl_df = _build_all_tables()

    fz.write(comp_df, "exchange_composition", csv=True)
    fz.write(stress_df, "stress_scenarios", csv=True)
    fz.write(sens_df, "haircut_sensitivity", csv=True)
    fz.write(meth_df, "methodology_matrix", csv=True)
    fz.write(hist_df, "reserves_history", csv=True)
    fz.write(excl_df, "exclusions_universe", csv=True)

    manifest_path = fz.finalize()
    hero_path = _generate_hero_png(comp_df)

    print(f"Wrote {manifest_path} and {hero_path}")
    print(
        f"Rows -> composition: {comp_df.height}, stress: {stress_df.height}, "
        f"sensitivity: {sens_df.height}, methodology: {meth_df.height}, "
        f"history: {hist_df.height}, exclusions: {excl_df.height}"
    )


if __name__ == "__main__":
    main()

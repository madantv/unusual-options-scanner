import os
from dataclasses import dataclass, field, replace


CORE_UNIVERSE = {
    "SPX", "SPY", "QQQ", "IWM", "DIA", "SMH", "SOXX", "XLK", "XLF", "XLE", "GLD", "USO", "SLV", "MTUM",
    "AAPL", "MSFT", "NVDA", "TSLA", "META", "AMZN", "GOOGL", "NFLX", "DIS", "ANT", "AVGO", "AMD", "PLTR", "COIN",
    "HOOD", "MSTR",
    "MU", "TSM", "ARM", "QCOM", "MRVL", "INTC", "AMAT", "LRCX", "KLAC", "ASML", "SNDK", "SMCI",
    "DELL", "VRT", "ANET", "NBIS", "AAOI", "CSCO", "HPE", "SKHY",
    "NOW", "ORCL", "CRM", "ADBE", "SNOW", "DDOG", "NET", "CRWD", "PANW", "ZS", "OKTA", "TEAM",
    "MDB", "SHOP",
    "BE", "VST", "CEG", "NRG", "OKLO", "FSLR", "ENPH",
    "PYPL", "SOFI", "AFRM", "UPST", "RBLX", "UBER", "ABNB",
    "JPM", "BAC", "MS", "GS", "C", "SCHW", "V", "MA", "AXP",
    "WMT", "TGT", "COST", "MCD", "CMG", "LULU", "NKE", "SBUX", "HD", "LOW",
    "LLY", "UNH", "MRNA", "REGN", "ISRG",
    "BA", "LMT", "CAT", "DE",
    "XOM", "CVX",
}

MEGA_ETFS = {"SPX", "SPY", "QQQ"}
INDEX_ETFS = {"IWM", "DIA", "SMH", "SOXX", "XLK", "XLF", "XLE", "GLD", "USO", "SLV", "MTUM"}
# Tickers whose alerts go to #index-flow: indexes, broad and sector ETFs, and leveraged index ETFs.
# Routing only; thresholds still follow ticker_group. Override with UOA_INDEX_FLOW_SYMBOLS.
INDEX_FLOW_SYMBOLS = MEGA_ETFS | INDEX_ETFS | {
    "NDX", "XSP", "VIX", "XLI", "XLP", "XLU", "XLV", "XLY", "XHB", "TLT", "IEF", "EEM", "EWZ", "FXI",
    "KWEB", "GDX", "GDXJ", "TQQQ", "SQQQ", "SOXL", "UVXY", "ARKK", "JETS", "UNG"}
# Route name -> environment variable holding that Discord channel's webhook. Routes without a
# webhook fall back to the main channel (DISCORD_UNUSUAL_OPTIONS_WEBHOOK).
ROUTE_WEBHOOK_ENV = {
    "0dte": "DISCORD_0DTE_WEBHOOK",
    "whales": "DISCORD_WHALES_WEBHOOK",
    "index": "DISCORD_INDEX_FLOW_WEBHOOK",
    "earnings": "DISCORD_EARNINGS_FLOW_WEBHOOK",
    "sentiment": "DISCORD_SENTIMENT_WEBHOOK",
    "recap": "DISCORD_DAILY_RECAP_WEBHOOK",
    "followups": "DISCORD_FOLLOWUPS_WEBHOOK",
    "status": "DISCORD_SCANNER_STATUS_WEBHOOK",
}


def ticker_group(symbol: str) -> str:
    """Threshold group a ticker belongs to: mega_etf, index_etf or single."""
    upper = symbol.upper()
    if upper in MEGA_ETFS:
        return "mega_etf"
    if upper in INDEX_ETFS:
        return "index_etf"
    return "single"


def csv_set(raw: str) -> set[str]:
    return {x.strip().upper() for x in raw.split(",") if x.strip()}


# Premium tiers from smallest to largest; "none" is below premium_large.
PREMIUM_TIERS = ("none", "large", "major", "whale", "extreme")


@dataclass(frozen=True)
class Thresholds:
    min_volume: int = 500
    min_volume_0dte: int = 350
    min_estimated_premium: float = 30_000
    vol_oi_unusual: float = 2.0
    vol_oi_very_unusual: float = 4.0
    vol_oi_extreme: float = 7.0
    premium_large: float = 100_000
    premium_major: float = 500_000
    premium_whale: float = 1_000_000
    premium_extreme_whale: float = 2_000_000
    min_5m_volume_increase: int = 600
    min_5m_volume_increase_0dte: int = 350
    min_score: int = 3
    ticker_cooldown_seconds: int = 600
    long_dte_min_volume: int = 250
    long_dte_min_vol_oi: float = 2.0
    long_dte_min_premium: float = 1_000_000
    long_dte_whale_min_days: int = 21
    long_dte_whale_max_days: int = 60
    long_dte_whale_min_premium: float = 1_000_000
    long_dte_whale_min_vol_oi: float = 1.0
    require_aggressor: bool = False
    min_extrinsic_share: float = 0.10
    max_spread_pct: float = 0.40
    rel_volume_min: float = 3.0
    iv_rise_min: float = 2.0
    extreme_min_confirmations: int = 2  # R14.1
    zero_dte_ignore_vol_oi: bool = False  # R21: on 0DTE, OI is yesterday's, so vol/OI measures churn

    def __post_init__(self) -> None:
        tiers = (self.premium_large, self.premium_major, self.premium_whale, self.premium_extreme_whale)
        if list(tiers) != sorted(tiers):
            raise ValueError(
                "premium tiers must increase: large <= major <= whale <= extreme whale, got "
                + " / ".join(f"{value:,.0f}" for value in tiers)
            )

    def premium_tier(self, premium: float) -> str:
        """The premium tier these thresholds put `premium` in (see PREMIUM_TIERS)."""
        floors = (self.premium_extreme_whale, self.premium_whale, self.premium_major, self.premium_large)
        for tier, floor in zip(reversed(PREMIUM_TIERS[1:]), floors):
            if premium >= floor:
                return tier
        return "none"


def premium_tier_rank(tier: str) -> int:
    """Position of a tier in PREMIUM_TIERS; unknown tiers (e.g. old state files) rank lowest."""
    return PREMIUM_TIERS.index(tier) if tier in PREMIUM_TIERS else 0


@dataclass(frozen=True)
class Settings:
    mode: str = "live"
    timezone: str = "America/New_York"
    poll_seconds: int = 60
    mock_cycles: int = 0
    data_dir: str = "data"
    discord_webhook: str = ""
    route_webhooks: dict = field(default_factory=dict)  # route -> webhook URL, from ROUTE_WEBHOOK_ENV
    index_flow_symbols: frozenset = frozenset(INDEX_FLOW_SYMBOLS)
    log_level: str = "INFO"
    core_universe: set[str] = field(default_factory=lambda: set(CORE_UNIVERSE))
    in_play: set[str] = field(default_factory=set)
    max_dte: int = 60
    strike_range_pct: float = 0.10
    cluster_min_contracts: int = 3
    cluster_max_strike_gap_pct: float = 0.025
    spread_max_volume_diff: float = 0.10  # R12.5: legs this close in 5-minute volume can be one order
    symbol_cooldown_seconds: int = 900
    max_whales_per_cycle: int = 3
    min_card_premium: float = 150_000
    daily_card_budget: int = 60  # R14.2: cards a trading day across all channels; 0 = off
    tape_enabled: bool = True  # R15.1: record each scan for replay
    tape_keep_days: int = 30
    calibration_enabled: bool = True  # R16: weekly calibration card, Fridays
    calibration_hour: int = 16
    calibration_minute: int = 45
    ratio_spreads_enabled: bool = False  # R19: hold back 1:2 legs; off until counted on tape
    daily_report_enabled: bool = True
    daily_report_hour: int = 16
    daily_report_minute: int = 5
    daily_report_top_count: int = 5
    scorecard_enabled: bool = True
    scorecard_hour: int = 16
    scorecard_minute: int = 30
    pdf_report_enabled: bool = True
    earnings_enabled: bool = True
    earnings_horizon_days: int = 45
    put_call_enabled: bool = True
    put_call_min_z: float = 2.0
    put_call_min_volume: int = 2_000
    oi_check_enabled: bool = True
    oi_check_hour: int = 9
    oi_check_minute: int = 0
    thresholds: Thresholds = field(default_factory=Thresholds)
    symbol_overrides: dict[str, Thresholds] = field(default_factory=dict)

    @property
    def active_universe(self) -> list[str]:
        return sorted(self.core_universe | self.in_play)

    def thresholds_for(self, symbol: str) -> Thresholds:
        return self.symbol_overrides.get(symbol.upper(), self.thresholds)


def load_settings() -> Settings:
    t = Thresholds(
        min_volume=int(os.getenv("UOA_MIN_VOLUME", "500")),
        min_volume_0dte=int(os.getenv("UOA_MIN_VOLUME_0DTE", "350")),
        min_estimated_premium=float(os.getenv("UOA_MIN_ESTIMATED_PREMIUM", "30000")),
        vol_oi_unusual=float(os.getenv("UOA_VOL_OI_UNUSUAL", "2.0")),
        vol_oi_very_unusual=float(os.getenv("UOA_VOL_OI_VERY_UNUSUAL", "4.0")),
        vol_oi_extreme=float(os.getenv("UOA_VOL_OI_EXTREME", "7.0")),
        premium_large=float(os.getenv("UOA_PREMIUM_LARGE", "100000")),
        premium_major=float(os.getenv("UOA_PREMIUM_MAJOR", "500000")),
        premium_whale=float(os.getenv("UOA_PREMIUM_WHALE", "1000000")),
        premium_extreme_whale=float(os.getenv("UOA_PREMIUM_EXTREME_WHALE", "2000000")),
        min_5m_volume_increase=int(os.getenv("UOA_MIN_5M_VOLUME_INCREASE", "600")),
        min_5m_volume_increase_0dte=int(os.getenv("UOA_MIN_5M_VOLUME_INCREASE_0DTE", "350")),
        min_score=int(os.getenv("UOA_MIN_SCORE", "3")),
        ticker_cooldown_seconds=int(os.getenv("UOA_TICKER_COOLDOWN_SECONDS", "600")),
        long_dte_min_volume=int(os.getenv("UOA_LONG_DTE_MIN_VOLUME", "250")),
        long_dte_min_vol_oi=float(os.getenv("UOA_LONG_DTE_MIN_VOL_OI", "2.0")),
        long_dte_min_premium=float(os.getenv("UOA_LONG_DTE_MIN_PREMIUM", "1000000")),
        long_dte_whale_min_days=int(os.getenv("UOA_LONG_DTE_WHALE_MIN_DAYS", "21")),
        long_dte_whale_max_days=int(os.getenv("UOA_LONG_DTE_WHALE_MAX_DAYS", "60")),
        long_dte_whale_min_premium=float(os.getenv("UOA_LONG_DTE_WHALE_MIN_PREMIUM", "1000000")),
        long_dte_whale_min_vol_oi=float(os.getenv("UOA_LONG_DTE_WHALE_MIN_VOL_OI", "1.0")),
        require_aggressor=os.getenv("UOA_REQUIRE_AGGRESSOR", "false").lower() in {"1", "true", "yes"},
        min_extrinsic_share=float(os.getenv("UOA_MIN_EXTRINSIC_SHARE", "0.10")),
        max_spread_pct=float(os.getenv("UOA_MAX_SPREAD_PCT", "0.40")),
        rel_volume_min=float(os.getenv("UOA_REL_VOLUME_MIN", "3.0")),
        iv_rise_min=float(os.getenv("UOA_IV_RISE_MIN", "2.0")),
        extreme_min_confirmations=int(os.getenv("UOA_EXTREME_MIN_CONFIRMATIONS", "2")),
        zero_dte_ignore_vol_oi=os.getenv("UOA_0DTE_IGNORE_VOL_OI", "false").lower() in {"1", "true", "yes"},
    )
    etf_t = replace(
        t,
        min_volume=int(os.getenv("UOA_INDEX_MIN_VOLUME", "2500")),
        min_volume_0dte=int(os.getenv("UOA_INDEX_MIN_VOLUME_0DTE", "3500")),
        min_5m_volume_increase=int(os.getenv("UOA_INDEX_MIN_5M_VOLUME_INCREASE", "2000")),
        min_5m_volume_increase_0dte=int(os.getenv("UOA_INDEX_MIN_5M_VOLUME_INCREASE_0DTE", "3000")),
        min_score=max(t.min_score, int(os.getenv("UOA_INDEX_MIN_SCORE", "4"))),
    )
    mega_etf_t = replace(
        etf_t,
        min_volume=int(os.getenv("UOA_MEGA_ETF_MIN_VOLUME", "7500")),
        min_volume_0dte=int(os.getenv("UOA_MEGA_ETF_MIN_VOLUME_0DTE", "12000")),
        min_5m_volume_increase=int(os.getenv("UOA_MEGA_ETF_MIN_5M_VOLUME_INCREASE", "5000")),
        min_5m_volume_increase_0dte=int(os.getenv("UOA_MEGA_ETF_MIN_5M_VOLUME_INCREASE_0DTE", "8000")),
        min_score=max(etf_t.min_score, int(os.getenv("UOA_MEGA_ETF_MIN_SCORE", "5"))),
        premium_large=float(os.getenv("UOA_MEGA_ETF_PREMIUM_LARGE", "500000")),
        premium_major=float(os.getenv("UOA_MEGA_ETF_PREMIUM_MAJOR", "1500000")),
        premium_whale=float(os.getenv("UOA_MEGA_ETF_PREMIUM_WHALE", "3000000")),
        premium_extreme_whale=float(os.getenv("UOA_MEGA_ETF_PREMIUM_EXTREME_WHALE", "5000000")),
        ticker_cooldown_seconds=int(os.getenv("UOA_MEGA_ETF_TICKER_COOLDOWN_SECONDS", "900")),
        long_dte_min_premium=float(os.getenv("UOA_MEGA_ETF_LONG_DTE_MIN_PREMIUM", "3000000")),
    )
    core = (csv_set(os.getenv("UOA_CORE_UNIVERSE", ",".join(sorted(CORE_UNIVERSE)))) or set(CORE_UNIVERSE)) | {"CSCO", "HPE", "SPX", "SKHY"}
    return Settings(
        mode=os.getenv("SCANNER_MODE", "live").lower(),
        timezone=os.getenv("SCANNER_TIMEZONE", "America/New_York"),
        poll_seconds=int(os.getenv("UOA_POLL_SECONDS", "60")),
        mock_cycles=int(os.getenv("UOA_MOCK_CYCLES", "0")),
        data_dir=os.getenv("DATA_DIR", "data"),
        discord_webhook=os.getenv("DISCORD_UNUSUAL_OPTIONS_WEBHOOK", ""),
        route_webhooks={route: os.getenv(env, "").strip() for route, env in ROUTE_WEBHOOK_ENV.items()
                        if os.getenv(env, "").strip()},
        index_flow_symbols=frozenset(csv_set(os.getenv("UOA_INDEX_FLOW_SYMBOLS", "")) or INDEX_FLOW_SYMBOLS),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        core_universe=core,
        in_play=csv_set(os.getenv("UOA_IN_PLAY", "")),
        max_dte=int(os.getenv("UOA_MAX_DTE", "60")),
        strike_range_pct=float(os.getenv("UOA_STRIKE_RANGE_PCT", "0.10")),
        cluster_min_contracts=int(os.getenv("UOA_CLUSTER_MIN_CONTRACTS", "3")),
        cluster_max_strike_gap_pct=float(os.getenv("UOA_CLUSTER_MAX_STRIKE_GAP_PCT", "0.025")),
        spread_max_volume_diff=float(os.getenv("UOA_SPREAD_MAX_VOLUME_DIFF", "0.10")),
        symbol_cooldown_seconds=int(os.getenv("UOA_SYMBOL_COOLDOWN_SECONDS", "900")),
        max_whales_per_cycle=max(0, int(os.getenv("UOA_MAX_WHALES_PER_CYCLE", "3"))),
        min_card_premium=max(150_000, float(os.getenv("UOA_MIN_CARD_PREMIUM", "150000"))),
        daily_card_budget=max(0, int(os.getenv("UOA_DAILY_CARD_BUDGET", "60"))),
        tape_enabled=os.getenv("UOA_TAPE_ENABLED", "true").lower() not in {"0", "false", "no"},
        tape_keep_days=max(1, int(os.getenv("UOA_TAPE_KEEP_DAYS", "30"))),
        calibration_enabled=os.getenv("UOA_CALIBRATION_ENABLED", "true").lower() not in {"0", "false", "no"},
        calibration_hour=int(os.getenv("UOA_CALIBRATION_HOUR", "16")),
        calibration_minute=int(os.getenv("UOA_CALIBRATION_MINUTE", "45")),
        ratio_spreads_enabled=os.getenv("UOA_RATIO_SPREADS_ENABLED", "false").lower() in {"1", "true", "yes"},
        daily_report_enabled=os.getenv("UOA_DAILY_REPORT_ENABLED", "true").lower() not in {"0", "false", "no"},
        daily_report_hour=int(os.getenv("UOA_DAILY_REPORT_HOUR", "16")),
        daily_report_minute=int(os.getenv("UOA_DAILY_REPORT_MINUTE", "5")),
        daily_report_top_count=int(os.getenv("UOA_DAILY_REPORT_TOP_COUNT", "5")),
        scorecard_enabled=os.getenv("UOA_SCORECARD_ENABLED", "true").lower() not in {"0", "false", "no"},
        scorecard_hour=int(os.getenv("UOA_SCORECARD_HOUR", "16")),
        scorecard_minute=int(os.getenv("UOA_SCORECARD_MINUTE", "30")),
        pdf_report_enabled=os.getenv("UOA_PDF_REPORT_ENABLED", "true").lower() not in {"0", "false", "no"},
        earnings_enabled=os.getenv("UOA_EARNINGS_ENABLED", "true").lower() not in {"0", "false", "no"},
        earnings_horizon_days=int(os.getenv("UOA_EARNINGS_HORIZON_DAYS", "45")),
        put_call_enabled=os.getenv("UOA_PUT_CALL_ENABLED", "true").lower() not in {"0", "false", "no"},
        put_call_min_z=float(os.getenv("UOA_PUT_CALL_MIN_Z", "2.0")),
        put_call_min_volume=int(os.getenv("UOA_PUT_CALL_MIN_VOLUME", "2000")),
        oi_check_enabled=os.getenv("UOA_OI_CHECK_ENABLED", "true").lower() not in {"0", "false", "no"},
        oi_check_hour=int(os.getenv("UOA_OI_CHECK_HOUR", "9")),
        oi_check_minute=int(os.getenv("UOA_OI_CHECK_MINUTE", "0")),
        thresholds=t,
        symbol_overrides={**{symbol: etf_t for symbol in INDEX_ETFS}, **{symbol: mega_etf_t for symbol in MEGA_ETFS}},
    )

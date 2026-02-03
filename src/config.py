"""
Configuration for Polymarket Trader
"""
import os
from dataclasses import dataclass, field
from typing import Optional
from pathlib import Path

@dataclass
class Config:
    # API endpoints
    data_api: str = "https://data-api.polymarket.com"
    gamma_api: str = "https://gamma-api.polymarket.com"
    clob_api: str = "https://clob.polymarket.com"
    ws_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    
    # Database
    db_path: Path = field(default_factory=lambda: Path.home() / "polymarket-trader" / "data" / "trader.db")
    
    # Signal thresholds
    min_trade_size: float = 5000.0  # Minimum USD to track
    whale_threshold: float = 25000.0  # "Whale" trade size
    mega_whale_threshold: float = 100000.0  # Massive trade
    
    # Smart money criteria
    min_resolved_markets: int = 20  # Need track record
    min_win_rate: float = 0.55  # Better than coin flip
    min_roi: float = 0.10  # 10% ROI minimum
    min_sample_size: int = 50  # Trades to consider "established"
    
    # Signal generation
    consensus_threshold: int = 2  # Smart traders on same side
    signal_cooldown_minutes: int = 5  # Don't spam same market
    max_signal_age_minutes: int = 30  # Signal expiry
    
    # Position sizing (Kelly criterion)
    kelly_fraction: float = 0.25  # Quarter Kelly for safety
    max_position_pct: float = 0.10  # Max 10% of bankroll per trade
    max_daily_trades: int = 10
    
    # Risk management
    stop_loss_pct: float = 0.20  # 20% stop loss
    take_profit_pct: float = 0.50  # 50% take profit
    max_drawdown_pct: float = 0.15  # Pause if down 15%
    
    # Notifications
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    discord_webhook: Optional[str] = None
    
    # Polling (fallback if WS fails)
    poll_interval_seconds: int = 10
    
    # Rate limiting
    requests_per_second: float = 5.0
    
    @classmethod
    def from_env(cls) -> "Config":
        """Load config from environment variables."""
        return cls(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID"),
            discord_webhook=os.getenv("DISCORD_WEBHOOK"),
            min_trade_size=float(os.getenv("MIN_TRADE_SIZE", "5000")),
            whale_threshold=float(os.getenv("WHALE_THRESHOLD", "25000")),
        )


# Global config instance
config = Config.from_env()

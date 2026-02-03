"""
Core data models for Polymarket Trader
"""
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional
import json


class Side(Enum):
    BUY = "BUY"
    SELL = "SELL"


class Outcome(Enum):
    YES = "Yes"
    NO = "No"


class MarketStatus(Enum):
    ACTIVE = "active"
    CLOSED = "closed"
    RESOLVED = "resolved"


class SignalStrength(Enum):
    WEAK = "weak"  # Single smart trader
    MODERATE = "moderate"  # 2 smart traders or 1 whale
    STRONG = "strong"  # 3+ smart traders or consensus
    VERY_STRONG = "very_strong"  # Multiple whales + high WR


@dataclass
class Market:
    """Polymarket prediction market."""
    id: str
    condition_id: str
    question: str
    slug: str
    category: str
    end_date: Optional[datetime]
    
    # Current state
    yes_price: float = 0.5
    no_price: float = 0.5
    volume: float = 0.0
    liquidity: float = 0.0
    
    # Resolution
    status: MarketStatus = MarketStatus.ACTIVE
    resolved_outcome: Optional[Outcome] = None
    resolution_time: Optional[datetime] = None
    
    @property
    def is_resolved(self) -> bool:
        return self.status == MarketStatus.RESOLVED
    
    def time_to_resolution(self) -> Optional[float]:
        """Hours until market ends."""
        if not self.end_date:
            return None
        delta = self.end_date - datetime.utcnow()
        return delta.total_seconds() / 3600


@dataclass
class Trade:
    """A single trade on Polymarket."""
    id: str  # Transaction hash
    timestamp: datetime
    trader_address: str
    market_id: str
    condition_id: str
    
    side: Side
    outcome: Outcome
    size_usd: float
    price: float
    
    # Enriched data
    market_name: Optional[str] = None
    market_slug: Optional[str] = None
    category: Optional[str] = None
    
    @property
    def is_whale(self) -> bool:
        from .config import config
        return self.size_usd >= config.whale_threshold
    
    @property
    def implied_probability(self) -> float:
        """What probability the trader is betting on."""
        if self.outcome == Outcome.YES:
            return self.price if self.side == Side.BUY else 1 - self.price
        else:
            return 1 - self.price if self.side == Side.BUY else self.price


@dataclass
class Position:
    """A trader's position in a market."""
    trader_address: str
    market_id: str
    outcome: Outcome
    
    shares: float
    avg_price: float
    current_value: float
    
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    
    @property
    def total_pnl(self) -> float:
        return self.realized_pnl + self.unrealized_pnl
    
    @property
    def roi(self) -> float:
        cost_basis = self.shares * self.avg_price
        if cost_basis == 0:
            return 0.0
        return self.total_pnl / cost_basis


@dataclass
class ResolvedPosition:
    """Final P&L for a resolved market."""
    trader_address: str
    market_id: str
    market_name: str
    category: str
    
    outcome_bet: Outcome
    winning_outcome: Outcome
    
    entry_price: float
    shares: float
    pnl: float
    
    entry_time: datetime
    resolution_time: datetime
    
    @property
    def won(self) -> bool:
        return self.pnl > 0
    
    @property
    def roi(self) -> float:
        cost = self.shares * self.entry_price
        if cost == 0:
            return 0.0
        return self.pnl / cost


@dataclass
class TraderStats:
    """Aggregated statistics for a trader."""
    address: str
    
    # Core metrics
    total_trades: int = 0
    total_volume: float = 0.0
    total_pnl: float = 0.0
    
    # Resolved market stats (the real deal)
    markets_traded: int = 0
    markets_won: int = 0
    markets_lost: int = 0
    
    # Calculated metrics
    win_rate: Optional[float] = None
    roi: Optional[float] = None
    avg_trade_size: Optional[float] = None
    
    # Category breakdown
    category_stats: dict = field(default_factory=dict)
    
    # Meta
    first_trade: Optional[datetime] = None
    last_trade: Optional[datetime] = None
    last_updated: Optional[datetime] = None
    
    @property
    def is_smart_money(self) -> bool:
        """Does this trader qualify as 'smart money'?"""
        from ..config import config
        
        if self.markets_won + self.markets_lost < config.min_resolved_markets:
            return False
        if self.win_rate is None or self.win_rate < config.min_win_rate:
            return False
        if self.roi is None or self.roi < config.min_roi:
            return False
        return True
    
    @property
    def account_age_days(self) -> Optional[int]:
        if not self.first_trade:
            return None
        return (datetime.utcnow() - self.first_trade).days
    
    def get_category_edge(self, category: str) -> Optional[float]:
        """Get win rate for specific category."""
        if category not in self.category_stats:
            return None
        stats = self.category_stats[category]
        total = stats.get("won", 0) + stats.get("lost", 0)
        if total < 5:
            return None
        return stats.get("won", 0) / total


@dataclass
class Signal:
    """A trading signal generated from smart money activity."""
    id: str
    created_at: datetime
    expires_at: datetime
    
    market_id: str
    market_name: str
    market_slug: str
    category: str
    
    # What to do
    recommended_side: Side
    recommended_outcome: Outcome
    entry_price: float
    
    # Why
    strength: SignalStrength
    confidence: float  # 0-1
    
    # Supporting evidence
    trigger_trades: list = field(default_factory=list)  # Trade IDs
    smart_money_count: int = 0
    total_volume: float = 0.0
    avg_win_rate: float = 0.0
    
    # Position sizing
    suggested_size_pct: float = 0.0  # % of bankroll
    kelly_size: float = 0.0
    
    # Tracking
    price_at_signal: float = 0.0
    current_price: Optional[float] = None
    executed: bool = False
    execution_price: Optional[float] = None
    
    def to_alert_text(self) -> str:
        """Format signal for notification."""
        emoji = {
            SignalStrength.WEAK: "📊",
            SignalStrength.MODERATE: "📈",
            SignalStrength.STRONG: "🔥",
            SignalStrength.VERY_STRONG: "🚨",
        }[self.strength]
        
        return f"""{emoji} **{self.strength.value.upper()} SIGNAL**

**{self.market_name}**
→ {self.recommended_side.value} {self.recommended_outcome.value} @ {self.entry_price:.2f}

**Evidence:**
• Smart traders: {self.smart_money_count}
• Avg win rate: {self.avg_win_rate:.1%}
• Volume: ${self.total_volume:,.0f}

**Suggested size:** {self.suggested_size_pct:.1%} of bankroll
**Confidence:** {self.confidence:.0%}

[Trade on Polymarket](https://polymarket.com/event/{self.market_slug})"""


@dataclass 
class Portfolio:
    """User's trading portfolio."""
    bankroll: float = 10000.0
    
    # Current state
    cash: float = 10000.0
    positions_value: float = 0.0
    
    # Performance
    total_pnl: float = 0.0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    
    # Risk tracking
    daily_pnl: float = 0.0
    max_drawdown: float = 0.0
    trades_today: int = 0
    
    # History
    peak_value: float = 10000.0
    
    @property
    def total_value(self) -> float:
        return self.cash + self.positions_value
    
    @property
    def current_drawdown(self) -> float:
        if self.peak_value == 0:
            return 0
        return (self.peak_value - self.total_value) / self.peak_value
    
    def can_trade(self, size: float) -> tuple[bool, str]:
        """Check if a trade is allowed."""
        from ..config import config
        
        if size > self.cash:
            return False, "Insufficient cash"
        if self.current_drawdown >= config.max_drawdown_pct:
            return False, f"Max drawdown reached ({self.current_drawdown:.1%})"
        if self.trades_today >= config.max_daily_trades:
            return False, "Daily trade limit reached"
        if size / self.total_value > config.max_position_pct:
            return False, f"Position too large (max {config.max_position_pct:.0%})"
        return True, "OK"

"""
Signal Engine - Generates trading signals from smart money activity.

This is the core logic that turns whale trades into actionable signals.
"""
import asyncio
import logging
import uuid
from datetime import datetime, timedelta
from typing import Optional
from collections import defaultdict

from ..config import config
from ..models.entities import (
    Trade, TraderStats, Signal, Market,
    Side, Outcome, SignalStrength
)
from ..services.polymarket_client import PolymarketClient
from ..services.database import Database

logger = logging.getLogger(__name__)


class SignalEngine:
    """
    Generates trading signals based on smart money activity.
    
    Signal types:
    1. Whale Alert - Single large trade from high WR trader
    2. Consensus - Multiple smart traders on same side
    3. Fade - Smart money betting against price movement
    4. Category Expert - Trader with edge in specific category
    """
    
    def __init__(self, client: PolymarketClient, db: Database):
        self.client = client
        self.db = db
        
        # In-memory caches
        self._smart_traders: dict[str, TraderStats] = {}
        self._recent_trades_by_market: dict[str, list[Trade]] = defaultdict(list)
        self._last_signal_by_market: dict[str, datetime] = {}
    
    async def initialize(self):
        """Load smart traders from DB and refresh from API."""
        logger.info("Initializing signal engine...")
        
        # Load cached smart traders
        cached = self.db.get_smart_money_traders()
        for stats in cached:
            self._smart_traders[stats.address] = stats
        logger.info(f"Loaded {len(cached)} smart traders from cache")
        
        # Refresh from leaderboard
        await self._refresh_smart_traders()
    
    async def _refresh_smart_traders(self):
        """Fetch top traders and analyze them."""
        logger.info("Refreshing smart trader list...")
        
        # Get top 200 traders by PnL
        leaderboard = await self.client.get_leaderboard(limit=200)
        
        new_smart = 0
        for entry in leaderboard:
            wallet = entry.get("proxyWallet", entry.get("userAddress", "")).lower()
            if not wallet:
                continue
            
            # Check if we need to refresh
            cached = self._smart_traders.get(wallet)
            if cached and cached.last_updated:
                age = datetime.utcnow() - cached.last_updated
                if age < timedelta(hours=6):
                    continue  # Recent enough
            
            # Analyze trader
            stats = await self.client.analyze_trader(wallet)
            
            if stats.is_smart_money:
                self._smart_traders[wallet] = stats
                self.db.save_trader_stats(stats)
                new_smart += 1
                logger.debug(f"Smart trader: {wallet[:10]}... WR={stats.win_rate:.1%} ROI={stats.roi:.1%}")
            
            await asyncio.sleep(0.2)  # Rate limit
        
        logger.info(f"Found {new_smart} new smart traders, total: {len(self._smart_traders)}")
    
    async def process_trade(self, trade: Trade) -> Optional[Signal]:
        """
        Process a single trade and potentially generate a signal.
        
        Returns a Signal if one should be generated, None otherwise.
        """
        # Skip small trades
        if trade.size_usd < config.min_trade_size:
            return None
        
        # Check if already processed
        if self.db.trade_exists(trade.id):
            return None
        
        # Save trade
        self.db.save_trade(trade)
        
        # Track by market for consensus detection
        self._recent_trades_by_market[trade.market_id].append(trade)
        self._cleanup_old_trades(trade.market_id)
        
        # Check signal cooldown for this market
        if self._in_cooldown(trade.market_id):
            logger.debug(f"Market {trade.market_id} in cooldown")
            return None
        
        # Get trader stats
        trader_stats = await self._get_trader_stats(trade.trader_address)
        
        # Evaluate signal conditions
        signal = await self._evaluate_signal(trade, trader_stats)
        
        if signal:
            self.db.save_signal(signal)
            self._last_signal_by_market[trade.market_id] = datetime.utcnow()
            logger.info(f"Generated {signal.strength.value} signal for {trade.market_name}")
        
        return signal
    
    async def process_trades_batch(self, trades: list[Trade]) -> list[Signal]:
        """Process multiple trades, return any generated signals."""
        signals = []
        for trade in trades:
            signal = await self.process_trade(trade)
            if signal:
                signals.append(signal)
        return signals
    
    async def _get_trader_stats(self, address: str) -> Optional[TraderStats]:
        """Get trader stats from cache or fetch."""
        address = address.lower()
        
        # Check cache
        if address in self._smart_traders:
            return self._smart_traders[address]
        
        # Check DB
        cached = self.db.get_trader_stats(address)
        if cached:
            if cached.last_updated and (datetime.utcnow() - cached.last_updated) < timedelta(hours=12):
                return cached
        
        # Fetch fresh (only for significant trades)
        stats = await self.client.analyze_trader(address)
        
        if stats.is_smart_money:
            self._smart_traders[address] = stats
        
        self.db.save_trader_stats(stats)
        return stats
    
    async def _evaluate_signal(
        self, 
        trade: Trade, 
        trader_stats: Optional[TraderStats]
    ) -> Optional[Signal]:
        """
        Evaluate if a trade should generate a signal.
        
        Factors considered:
        - Is trader smart money?
        - Trade size (whale?)
        - Consensus with other smart traders
        - Category expertise
        - Market liquidity
        - Time to resolution
        """
        is_smart = trader_stats and trader_stats.is_smart_money
        is_whale = trade.size_usd >= config.whale_threshold
        is_mega_whale = trade.size_usd >= config.mega_whale_threshold
        
        # Must have at least one signal trigger
        if not is_smart and not is_whale:
            return None
        
        # Check for consensus
        consensus = self._check_consensus(trade)
        
        # Calculate signal strength
        strength = self._calculate_strength(
            is_smart=is_smart,
            is_whale=is_whale,
            is_mega_whale=is_mega_whale,
            consensus_count=consensus["count"],
            trader_stats=trader_stats,
            trade=trade
        )
        
        # Calculate confidence score (0-1)
        confidence = self._calculate_confidence(
            trade=trade,
            trader_stats=trader_stats,
            consensus=consensus,
            strength=strength
        )
        
        # Get market for pricing
        market = await self.client.get_market(trade.market_id)
        current_price = market.yes_price if trade.outcome == Outcome.YES else market.no_price if market else trade.price
        
        # Calculate position size
        kelly_size, suggested_pct = self._calculate_position_size(
            confidence=confidence,
            win_rate=trader_stats.win_rate if trader_stats else 0.5,
            odds=current_price
        )
        
        # Build signal
        signal = Signal(
            id=str(uuid.uuid4()),
            created_at=datetime.utcnow(),
            expires_at=datetime.utcnow() + timedelta(minutes=config.max_signal_age_minutes),
            market_id=trade.market_id,
            market_name=trade.market_name or "Unknown",
            market_slug=trade.market_slug or "",
            category=trade.category or "other",
            recommended_side=trade.side,
            recommended_outcome=trade.outcome,
            entry_price=current_price,
            strength=strength,
            confidence=confidence,
            trigger_trades=[trade.id] + [t.id for t in consensus.get("trades", [])],
            smart_money_count=consensus["smart_count"],
            total_volume=consensus["total_volume"],
            avg_win_rate=consensus["avg_win_rate"],
            suggested_size_pct=suggested_pct,
            kelly_size=kelly_size,
            price_at_signal=current_price,
        )
        
        return signal
    
    def _check_consensus(self, trade: Trade) -> dict:
        """Check for consensus among smart traders on same market/side."""
        recent = self._recent_trades_by_market.get(trade.market_id, [])
        
        # Filter to same side trades in last 30 minutes
        cutoff = datetime.utcnow() - timedelta(minutes=30)
        same_side = [
            t for t in recent
            if t.outcome == trade.outcome 
            and t.side == trade.side
            and t.timestamp > cutoff
            and t.id != trade.id
        ]
        
        # Count unique smart traders
        smart_traders = set()
        total_volume = trade.size_usd
        win_rates = []
        
        for t in same_side:
            stats = self._smart_traders.get(t.trader_address.lower())
            if stats and stats.is_smart_money:
                smart_traders.add(t.trader_address)
                if stats.win_rate:
                    win_rates.append(stats.win_rate)
            total_volume += t.size_usd
        
        # Include current trader if smart
        current_stats = self._smart_traders.get(trade.trader_address.lower())
        if current_stats and current_stats.is_smart_money:
            smart_traders.add(trade.trader_address)
            if current_stats.win_rate:
                win_rates.append(current_stats.win_rate)
        
        return {
            "count": len(same_side) + 1,  # Include current trade
            "smart_count": len(smart_traders),
            "trades": same_side,
            "total_volume": total_volume,
            "avg_win_rate": sum(win_rates) / len(win_rates) if win_rates else 0,
        }
    
    def _calculate_strength(
        self,
        is_smart: bool,
        is_whale: bool,
        is_mega_whale: bool,
        consensus_count: int,
        trader_stats: Optional[TraderStats],
        trade: Trade
    ) -> SignalStrength:
        """Calculate signal strength from factors."""
        score = 0
        
        # Smart money base
        if is_smart:
            score += 2
            # Bonus for very high win rate
            if trader_stats and trader_stats.win_rate and trader_stats.win_rate > 0.65:
                score += 1
            # Bonus for category expertise
            if trader_stats and trade.category:
                cat_edge = trader_stats.get_category_edge(trade.category)
                if cat_edge and cat_edge > 0.60:
                    score += 1
        
        # Whale bonuses
        if is_mega_whale:
            score += 3
        elif is_whale:
            score += 2
        
        # Consensus bonus
        if consensus_count >= 3:
            score += 2
        elif consensus_count >= 2:
            score += 1
        
        # Map score to strength
        if score >= 6:
            return SignalStrength.VERY_STRONG
        elif score >= 4:
            return SignalStrength.STRONG
        elif score >= 2:
            return SignalStrength.MODERATE
        else:
            return SignalStrength.WEAK
    
    def _calculate_confidence(
        self,
        trade: Trade,
        trader_stats: Optional[TraderStats],
        consensus: dict,
        strength: SignalStrength
    ) -> float:
        """Calculate confidence score (0-1)."""
        confidence = 0.5  # Base
        
        # Win rate contribution
        if trader_stats and trader_stats.win_rate:
            # Scale from 50% to 100% based on win rate above 50%
            excess_wr = max(0, trader_stats.win_rate - 0.5) * 2
            confidence += excess_wr * 0.2
        
        # Consensus contribution
        if consensus["smart_count"] >= 3:
            confidence += 0.15
        elif consensus["smart_count"] >= 2:
            confidence += 0.10
        
        # Volume contribution (log scale)
        import math
        vol_score = min(0.15, math.log10(consensus["total_volume"] / 1000) * 0.03)
        confidence += vol_score
        
        # Strength contribution
        strength_bonus = {
            SignalStrength.WEAK: 0,
            SignalStrength.MODERATE: 0.05,
            SignalStrength.STRONG: 0.10,
            SignalStrength.VERY_STRONG: 0.15,
        }
        confidence += strength_bonus.get(strength, 0)
        
        return min(0.95, confidence)  # Cap at 95%
    
    def _calculate_position_size(
        self,
        confidence: float,
        win_rate: float,
        odds: float
    ) -> tuple[float, float]:
        """
        Calculate position size using fractional Kelly criterion.
        
        Kelly formula: f* = (bp - q) / b
        where:
        - b = odds (decimal) - 1
        - p = probability of winning
        - q = probability of losing (1 - p)
        
        Returns (kelly_fraction, suggested_pct)
        """
        if odds <= 0 or odds >= 1:
            return 0, 0
        
        # Use confidence-adjusted win rate
        p = min(0.9, max(0.51, win_rate * confidence + 0.5 * (1 - confidence)))
        q = 1 - p
        
        # Calculate implied decimal odds
        b = (1 / odds) - 1  # Convert probability to decimal odds
        
        # Kelly fraction
        kelly = (b * p - q) / b if b > 0 else 0
        kelly = max(0, kelly)  # No negative sizing
        
        # Apply fractional Kelly for safety
        kelly_adjusted = kelly * config.kelly_fraction
        
        # Cap at max position size
        suggested = min(kelly_adjusted, config.max_position_pct)
        
        return kelly_adjusted, suggested
    
    def _in_cooldown(self, market_id: str) -> bool:
        """Check if market is in signal cooldown."""
        last = self._last_signal_by_market.get(market_id)
        if not last:
            return False
        
        elapsed = (datetime.utcnow() - last).total_seconds() / 60
        return elapsed < config.signal_cooldown_minutes
    
    def _cleanup_old_trades(self, market_id: str):
        """Remove old trades from memory cache."""
        cutoff = datetime.utcnow() - timedelta(hours=1)
        self._recent_trades_by_market[market_id] = [
            t for t in self._recent_trades_by_market[market_id]
            if t.timestamp > cutoff
        ]


class BacktestEngine:
    """
    Backtest signal strategies against historical data.
    
    This answers: "If I had followed these signals, would I have made money?"
    """
    
    def __init__(self, db: Database):
        self.db = db
    
    def run_backtest(
        self,
        start_date: str,
        end_date: str,
        min_confidence: float = 0.6,
        min_strength: SignalStrength = SignalStrength.MODERATE,
        initial_bankroll: float = 10000
    ) -> dict:
        """
        Run backtest on historical signals.
        
        Returns performance metrics.
        """
        # This would need historical signal data and market resolutions
        # Placeholder for now - would be implemented once we have data
        
        results = {
            "strategy": f"confidence>{min_confidence}, strength>={min_strength.value}",
            "start_date": start_date,
            "end_date": end_date,
            "initial_bankroll": initial_bankroll,
            "final_bankroll": 0,
            "total_signals": 0,
            "signals_taken": 0,
            "winning_trades": 0,
            "losing_trades": 0,
            "total_pnl": 0,
            "roi": 0,
            "max_drawdown": 0,
            "sharpe_ratio": 0,
            "win_rate": 0,
        }
        
        return results
    
    def analyze_signal_performance(self, days: int = 30) -> dict:
        """
        Analyze how signals performed after generation.
        
        Tracks:
        - Price movement after signal
        - Win rate by signal strength
        - Best performing categories
        """
        # Would analyze historical signals vs outcomes
        return {
            "period_days": days,
            "total_signals": 0,
            "by_strength": {},
            "by_category": {},
            "avg_price_move": 0,
        }

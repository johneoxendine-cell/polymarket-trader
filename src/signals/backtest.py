"""
Backtesting engine for Polymarket trading strategies.

This is CRITICAL - proves whether following smart money actually works.
"""
import asyncio
import logging
from datetime import datetime, timedelta
from dataclasses import dataclass, field
from typing import Optional
from collections import defaultdict
import json

from ..config import config
from ..models.entities import (
    Trade, Signal, TraderStats, Side, Outcome, SignalStrength
)
from ..services.database import Database
from ..services.polymarket_client import PolymarketClient

logger = logging.getLogger(__name__)


@dataclass
class BacktestTrade:
    """A simulated trade in backtest."""
    signal_id: str
    market_id: str
    market_name: str
    
    entry_time: datetime
    entry_price: float
    side: Side
    outcome: Outcome
    
    size_usd: float
    shares: float
    
    # Exit (filled when closed)
    exit_time: Optional[datetime] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None  # resolved, stop_loss, take_profit, timeout
    
    # P&L
    pnl: float = 0
    pnl_pct: float = 0
    
    @property
    def is_open(self) -> bool:
        return self.exit_time is None
    
    @property
    def won(self) -> bool:
        return self.pnl > 0


@dataclass
class BacktestResult:
    """Results from a backtest run."""
    # Config
    strategy_name: str
    start_date: datetime
    end_date: datetime
    initial_capital: float
    
    # Performance
    final_capital: float = 0
    total_pnl: float = 0
    total_return: float = 0  # %
    
    # Trade stats
    total_signals: int = 0
    signals_taken: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    
    # Risk metrics
    max_drawdown: float = 0
    max_drawdown_pct: float = 0
    sharpe_ratio: float = 0
    sortino_ratio: float = 0
    
    # Averages
    avg_win: float = 0
    avg_loss: float = 0
    win_rate: float = 0
    profit_factor: float = 0
    
    # By category
    category_results: dict = field(default_factory=dict)
    
    # By signal strength
    strength_results: dict = field(default_factory=dict)
    
    # Trade log
    trades: list = field(default_factory=list)
    equity_curve: list = field(default_factory=list)
    
    def summary(self) -> str:
        """Human-readable summary."""
        return f"""
=== BACKTEST RESULTS: {self.strategy_name} ===
Period: {self.start_date.date()} to {self.end_date.date()}

PERFORMANCE:
  Initial Capital: ${self.initial_capital:,.2f}
  Final Capital:   ${self.final_capital:,.2f}
  Total P&L:       ${self.total_pnl:+,.2f} ({self.total_return:+.1f}%)
  
TRADES:
  Signals Generated: {self.total_signals}
  Trades Taken:      {self.signals_taken}
  Winners:           {self.winning_trades} ({self.win_rate:.1%})
  Losers:            {self.losing_trades}
  
RISK:
  Max Drawdown:      ${self.max_drawdown:,.2f} ({self.max_drawdown_pct:.1%})
  Sharpe Ratio:      {self.sharpe_ratio:.2f}
  Profit Factor:     {self.profit_factor:.2f}
  
AVERAGES:
  Avg Win:           ${self.avg_win:,.2f}
  Avg Loss:          ${self.avg_loss:,.2f}
"""


class BacktestEngine:
    """
    Historical backtesting for smart money strategies.
    
    Simulates:
    1. Detecting smart money trades
    2. Generating signals
    3. Executing trades with position sizing
    4. Tracking P&L through market resolutions
    """
    
    def __init__(
        self,
        db: Optional[Database] = None,
        client: Optional[PolymarketClient] = None
    ):
        self.db = db or Database()
        self.client = client or PolymarketClient()
    
    async def run_backtest(
        self,
        strategy_name: str = "smart_money_follow",
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        initial_capital: float = 10000,
        min_signal_strength: SignalStrength = SignalStrength.MODERATE,
        min_confidence: float = 0.55,
        position_size_pct: float = 0.05,  # 5% per trade
        max_positions: int = 10,
        use_kelly: bool = True,
        stop_loss_pct: float = 0.25,
        take_profit_pct: float = 0.50,
    ) -> BacktestResult:
        """
        Run a full backtest.
        
        This uses historical data to simulate what would have happened
        if we followed the smart money signals.
        """
        # Default date range: last 90 days
        if not end_date:
            end_date = datetime.utcnow()
        if not start_date:
            start_date = end_date - timedelta(days=90)
        
        logger.info(f"Running backtest: {start_date.date()} to {end_date.date()}")
        
        result = BacktestResult(
            strategy_name=strategy_name,
            start_date=start_date,
            end_date=end_date,
            initial_capital=initial_capital,
            final_capital=initial_capital,
        )
        
        # Get historical trades from DB
        trades = await self._get_historical_trades(start_date, end_date)
        logger.info(f"Loaded {len(trades)} historical trades")
        
        if not trades:
            logger.warning("No historical data for backtest")
            return result
        
        # Get smart traders
        smart_traders = await self._identify_smart_traders(trades, start_date)
        logger.info(f"Identified {len(smart_traders)} smart traders")
        
        # Simulation state
        capital = initial_capital
        positions: list[BacktestTrade] = []
        equity_curve = [(start_date, capital)]
        peak_capital = capital
        
        # Group trades by day for processing
        trades_by_day = defaultdict(list)
        for trade in trades:
            day = trade.timestamp.date()
            trades_by_day[day].append(trade)
        
        # Process each day
        current_date = start_date
        while current_date <= end_date:
            day = current_date.date()
            day_trades = trades_by_day.get(day, [])
            
            # Check for market resolutions and close positions
            for pos in positions[:]:
                if pos.is_open:
                    resolution = await self._check_resolution(pos.market_id, current_date)
                    if resolution:
                        self._close_position(pos, resolution, "resolved", current_date)
                        capital += pos.size_usd + pos.pnl
            
            # Check stop loss / take profit
            for pos in positions[:]:
                if pos.is_open:
                    current_price = await self._get_price_at_time(
                        pos.market_id, pos.outcome, current_date
                    )
                    if current_price:
                        pos_pnl_pct = (current_price - pos.entry_price) / pos.entry_price
                        
                        if pos_pnl_pct <= -stop_loss_pct:
                            self._close_position(pos, current_price, "stop_loss", current_date)
                            capital += pos.size_usd + pos.pnl
                        elif pos_pnl_pct >= take_profit_pct:
                            self._close_position(pos, current_price, "take_profit", current_date)
                            capital += pos.size_usd + pos.pnl
            
            # Generate signals from today's smart money trades
            for trade in day_trades:
                if trade.trader_address not in smart_traders:
                    continue
                
                if trade.size_usd < config.min_trade_size:
                    continue
                
                result.total_signals += 1
                
                # Calculate signal strength
                trader_stats = smart_traders[trade.trader_address]
                strength = self._calculate_strength(trade, trader_stats)
                confidence = self._calculate_confidence(trade, trader_stats)
                
                # Check if signal meets criteria
                strength_order = [s for s in SignalStrength]
                if strength_order.index(strength) < strength_order.index(min_signal_strength):
                    continue
                
                if confidence < min_confidence:
                    continue
                
                # Check position limits
                open_positions = [p for p in positions if p.is_open]
                if len(open_positions) >= max_positions:
                    continue
                
                # Check if already have position in this market
                if any(p.market_id == trade.market_id and p.is_open for p in positions):
                    continue
                
                # Calculate position size
                if use_kelly:
                    size_pct = self._kelly_size(
                        win_prob=trader_stats.win_rate or 0.55,
                        odds=trade.price,
                        fraction=0.25
                    )
                    size_pct = min(size_pct, position_size_pct)
                else:
                    size_pct = position_size_pct
                
                size_usd = capital * size_pct
                
                if size_usd < 100:  # Min trade size
                    continue
                
                # Open position
                shares = size_usd / trade.price
                position = BacktestTrade(
                    signal_id=f"bt_{trade.id}",
                    market_id=trade.market_id,
                    market_name=trade.market_name or "Unknown",
                    entry_time=trade.timestamp,
                    entry_price=trade.price,
                    side=trade.side,
                    outcome=trade.outcome,
                    size_usd=size_usd,
                    shares=shares,
                )
                
                positions.append(position)
                capital -= size_usd
                result.signals_taken += 1
                
                logger.debug(
                    f"Opened position: {trade.market_name} "
                    f"{trade.outcome.value} @ {trade.price:.2f} "
                    f"${size_usd:,.0f}"
                )
            
            # Track equity
            open_value = sum(
                p.shares * await self._get_price_at_time(p.market_id, p.outcome, current_date) or p.entry_price
                for p in positions if p.is_open
            )
            total_equity = capital + open_value
            equity_curve.append((current_date, total_equity))
            
            # Track drawdown
            peak_capital = max(peak_capital, total_equity)
            drawdown = peak_capital - total_equity
            result.max_drawdown = max(result.max_drawdown, drawdown)
            
            current_date += timedelta(days=1)
        
        # Close any remaining positions at current prices
        for pos in positions:
            if pos.is_open:
                current_price = await self._get_price_at_time(
                    pos.market_id, pos.outcome, end_date
                ) or pos.entry_price
                self._close_position(pos, current_price, "timeout", end_date)
                capital += pos.size_usd + pos.pnl
        
        # Calculate final metrics
        result.final_capital = capital
        result.total_pnl = capital - initial_capital
        result.total_return = (capital / initial_capital - 1) * 100
        result.trades = positions
        result.equity_curve = equity_curve
        
        # Win/loss stats
        closed_trades = [p for p in positions if not p.is_open]
        winners = [p for p in closed_trades if p.won]
        losers = [p for p in closed_trades if not p.won]
        
        result.winning_trades = len(winners)
        result.losing_trades = len(losers)
        
        if closed_trades:
            result.win_rate = len(winners) / len(closed_trades)
        
        if winners:
            result.avg_win = sum(p.pnl for p in winners) / len(winners)
        
        if losers:
            result.avg_loss = sum(p.pnl for p in losers) / len(losers)
        
        # Profit factor
        gross_profit = sum(p.pnl for p in winners)
        gross_loss = abs(sum(p.pnl for p in losers))
        if gross_loss > 0:
            result.profit_factor = gross_profit / gross_loss
        
        # Drawdown %
        if peak_capital > 0:
            result.max_drawdown_pct = result.max_drawdown / peak_capital
        
        # Sharpe ratio (simplified)
        if len(equity_curve) > 1:
            returns = []
            for i in range(1, len(equity_curve)):
                prev = equity_curve[i-1][1]
                curr = equity_curve[i][1]
                if prev > 0:
                    returns.append((curr - prev) / prev)
            
            if returns:
                import statistics
                avg_return = statistics.mean(returns)
                std_return = statistics.stdev(returns) if len(returns) > 1 else 1
                if std_return > 0:
                    result.sharpe_ratio = (avg_return * 252) / (std_return * (252 ** 0.5))
        
        # Results by category
        for pos in closed_trades:
            cat = pos.market_name.split()[0] if pos.market_name else "other"
            if cat not in result.category_results:
                result.category_results[cat] = {"trades": 0, "wins": 0, "pnl": 0}
            result.category_results[cat]["trades"] += 1
            result.category_results[cat]["pnl"] += pos.pnl
            if pos.won:
                result.category_results[cat]["wins"] += 1
        
        logger.info(f"Backtest complete: {result.total_return:+.1f}% return")
        
        # Save results
        self.db.save_backtest_result(
            strategy=strategy_name,
            start_date=start_date.isoformat(),
            end_date=end_date.isoformat(),
            total_signals=result.total_signals,
            signals_taken=result.signals_taken,
            winning_trades=result.winning_trades,
            losing_trades=result.losing_trades,
            total_pnl=result.total_pnl,
            roi=result.total_return,
            max_drawdown=result.max_drawdown_pct,
            sharpe_ratio=result.sharpe_ratio,
            parameters={
                "min_signal_strength": min_signal_strength.value,
                "min_confidence": min_confidence,
                "position_size_pct": position_size_pct,
                "use_kelly": use_kelly,
            }
        )
        
        return result
    
    def _close_position(
        self, 
        pos: BacktestTrade, 
        exit_price: float, 
        reason: str,
        exit_time: datetime
    ):
        """Close a position and calculate P&L."""
        pos.exit_time = exit_time
        pos.exit_price = exit_price
        pos.exit_reason = reason
        
        # P&L calculation
        if reason == "resolved":
            # Binary outcome: win all or lose all
            if exit_price >= 0.99:  # Won
                pos.pnl = pos.shares * 1.0 - pos.size_usd
            else:  # Lost
                pos.pnl = -pos.size_usd
        else:
            # Mark to market
            exit_value = pos.shares * exit_price
            pos.pnl = exit_value - pos.size_usd
        
        pos.pnl_pct = pos.pnl / pos.size_usd if pos.size_usd > 0 else 0
    
    async def _get_historical_trades(
        self, 
        start_date: datetime, 
        end_date: datetime
    ) -> list[Trade]:
        """Get historical trades from database."""
        with self.db._conn() as conn:
            rows = conn.execute("""
                SELECT * FROM trades 
                WHERE timestamp >= ? AND timestamp <= ?
                ORDER BY timestamp
            """, (start_date.isoformat(), end_date.isoformat())).fetchall()
            
            return [self.db._row_to_trade(r) for r in rows]
    
    async def _identify_smart_traders(
        self, 
        trades: list[Trade],
        as_of: datetime
    ) -> dict[str, TraderStats]:
        """Identify smart traders from historical data."""
        # Get cached smart traders
        smart = {}
        for stats in self.db.get_smart_money_traders():
            if stats.is_smart_money:
                smart[stats.address] = stats
        
        return smart
    
    async def _check_resolution(
        self, 
        market_id: str, 
        as_of: datetime
    ) -> Optional[float]:
        """Check if market has resolved."""
        # Would check market resolution status
        # Returns 1.0 if YES won, 0.0 if NO won, None if not resolved
        market = await self.client.get_market(market_id)
        if market and market.is_resolved:
            if market.resolved_outcome == Outcome.YES:
                return 1.0
            else:
                return 0.0
        return None
    
    async def _get_price_at_time(
        self, 
        market_id: str, 
        outcome: Outcome,
        at_time: datetime
    ) -> Optional[float]:
        """Get historical price (simplified - uses current for now)."""
        # In production, would use price history API
        return await self.client.get_current_price(market_id, outcome)
    
    def _calculate_strength(self, trade: Trade, stats: TraderStats) -> SignalStrength:
        """Calculate signal strength for backtest."""
        score = 0
        
        if stats.is_smart_money:
            score += 2
        
        if stats.win_rate and stats.win_rate > 0.65:
            score += 1
        
        if trade.size_usd >= config.mega_whale_threshold:
            score += 3
        elif trade.size_usd >= config.whale_threshold:
            score += 2
        
        if score >= 5:
            return SignalStrength.VERY_STRONG
        elif score >= 3:
            return SignalStrength.STRONG
        elif score >= 2:
            return SignalStrength.MODERATE
        return SignalStrength.WEAK
    
    def _calculate_confidence(self, trade: Trade, stats: TraderStats) -> float:
        """Calculate confidence score for backtest."""
        confidence = 0.5
        
        if stats.win_rate:
            confidence += (stats.win_rate - 0.5) * 0.4
        
        if stats.roi and stats.roi > 0.2:
            confidence += 0.1
        
        return min(0.9, confidence)
    
    def _kelly_size(
        self, 
        win_prob: float, 
        odds: float, 
        fraction: float = 0.25
    ) -> float:
        """Calculate Kelly criterion position size."""
        if odds <= 0 or odds >= 1:
            return 0
        
        b = (1 / odds) - 1
        p = win_prob
        q = 1 - p
        
        kelly = (b * p - q) / b if b > 0 else 0
        kelly = max(0, kelly)
        
        return kelly * fraction


async def run_quick_backtest():
    """Quick backtest for testing."""
    engine = BacktestEngine()
    result = await engine.run_backtest(
        strategy_name="test_strategy",
        initial_capital=10000,
        min_signal_strength=SignalStrength.MODERATE,
    )
    print(result.summary())
    return result


if __name__ == "__main__":
    asyncio.run(run_quick_backtest())

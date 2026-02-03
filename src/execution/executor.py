"""
Trade Execution Layer

Handles actually placing trades on Polymarket.
Supports both manual (via links) and automated execution.
"""
import asyncio
import logging
from datetime import datetime
from typing import Optional
from dataclasses import dataclass
from enum import Enum

from ..config import config
from ..models.entities import Signal, Side, Outcome, Portfolio
from ..services.database import Database
from ..services.polymarket_client import PolymarketClient

logger = logging.getLogger(__name__)


class ExecutionMode(Enum):
    MANUAL = "manual"  # Just send notifications with links
    PAPER = "paper"  # Simulated trades, track P&L
    LIVE = "live"  # Actual trades via API


@dataclass
class ExecutionResult:
    success: bool
    signal_id: str
    mode: ExecutionMode
    
    # Trade details
    market_id: Optional[str] = None
    side: Optional[Side] = None
    outcome: Optional[Outcome] = None
    size_usd: float = 0
    entry_price: float = 0
    
    # For live trades
    transaction_hash: Optional[str] = None
    
    # Errors
    error: Optional[str] = None
    
    @property
    def summary(self) -> str:
        if not self.success:
            return f"❌ Failed: {self.error}"
        return f"✅ {self.mode.value.upper()}: {self.side.value} {self.outcome.value} ${self.size_usd:,.0f} @ {self.entry_price:.2f}"


class TradeExecutor:
    """
    Executes trades based on signals.
    
    Modes:
    - MANUAL: Just track, user executes manually
    - PAPER: Simulated execution for testing
    - LIVE: Real trades via Polymarket API (requires API keys)
    """
    
    def __init__(
        self,
        mode: ExecutionMode = ExecutionMode.PAPER,
        db: Optional[Database] = None,
        client: Optional[PolymarketClient] = None
    ):
        self.mode = mode
        self.db = db or Database()
        self.client = client or PolymarketClient()
        
        # For live trading (would need Polymarket API credentials)
        self._api_key: Optional[str] = None
        self._api_secret: Optional[str] = None
    
    async def execute_signal(
        self,
        signal: Signal,
        size_override: Optional[float] = None
    ) -> ExecutionResult:
        """
        Execute a trading signal.
        
        Args:
            signal: The signal to execute
            size_override: Override the suggested position size (in USD)
        
        Returns:
            ExecutionResult with trade details
        """
        # Get portfolio state
        portfolio = self.db.get_portfolio()
        bankroll = portfolio.get("cash", 10000)
        
        # Calculate trade size
        if size_override:
            size_usd = size_override
        else:
            size_usd = bankroll * signal.suggested_size_pct
        
        # Risk checks
        can_trade, reason = self._check_risk(portfolio, size_usd)
        if not can_trade:
            return ExecutionResult(
                success=False,
                signal_id=signal.id,
                mode=self.mode,
                error=reason
            )
        
        # Get current price
        current_price = await self.client.get_current_price(
            signal.market_id, 
            signal.recommended_outcome
        )
        
        if current_price is None:
            return ExecutionResult(
                success=False,
                signal_id=signal.id,
                mode=self.mode,
                error="Could not fetch current price"
            )
        
        # Check if price moved too much
        price_diff = abs(current_price - signal.entry_price) / signal.entry_price
        if price_diff > 0.10:  # 10% slippage limit
            return ExecutionResult(
                success=False,
                signal_id=signal.id,
                mode=self.mode,
                error=f"Price moved too much: {signal.entry_price:.2f} → {current_price:.2f}"
            )
        
        # Execute based on mode
        if self.mode == ExecutionMode.MANUAL:
            result = await self._execute_manual(signal, size_usd, current_price)
        elif self.mode == ExecutionMode.PAPER:
            result = await self._execute_paper(signal, size_usd, current_price)
        elif self.mode == ExecutionMode.LIVE:
            result = await self._execute_live(signal, size_usd, current_price)
        else:
            result = ExecutionResult(
                success=False,
                signal_id=signal.id,
                mode=self.mode,
                error=f"Unknown mode: {self.mode}"
            )
        
        # Update signal as executed
        if result.success:
            self.db.mark_signal_executed(signal.id, current_price)
        
        return result
    
    def _check_risk(self, portfolio: dict, size_usd: float) -> tuple[bool, str]:
        """Check if trade passes risk checks."""
        cash = portfolio.get("cash", 0)
        total_value = cash + portfolio.get("positions_value", 0)
        peak_value = portfolio.get("peak_value", total_value)
        trades_today = portfolio.get("trades_today", 0)
        
        # Check cash
        if size_usd > cash:
            return False, f"Insufficient cash: need ${size_usd:,.0f}, have ${cash:,.0f}"
        
        # Check max position size
        if total_value > 0 and size_usd / total_value > config.max_position_pct:
            return False, f"Position too large: {size_usd/total_value:.1%} > {config.max_position_pct:.1%}"
        
        # Check drawdown
        if peak_value > 0:
            drawdown = (peak_value - total_value) / peak_value
            if drawdown >= config.max_drawdown_pct:
                return False, f"Max drawdown reached: {drawdown:.1%}"
        
        # Check daily trade limit
        if trades_today >= config.max_daily_trades:
            return False, f"Daily trade limit reached: {trades_today}"
        
        return True, "OK"
    
    async def _execute_manual(
        self,
        signal: Signal,
        size_usd: float,
        price: float
    ) -> ExecutionResult:
        """Manual execution - just log and track."""
        logger.info(f"Manual signal: {signal.market_name} - {signal.recommended_side.value} ${size_usd:,.0f}")
        
        return ExecutionResult(
            success=True,
            signal_id=signal.id,
            mode=ExecutionMode.MANUAL,
            market_id=signal.market_id,
            side=signal.recommended_side,
            outcome=signal.recommended_outcome,
            size_usd=size_usd,
            entry_price=price,
        )
    
    async def _execute_paper(
        self,
        signal: Signal,
        size_usd: float,
        price: float
    ) -> ExecutionResult:
        """Paper trading - simulate execution and track P&L."""
        # Calculate shares
        shares = size_usd / price
        
        # Record position in DB
        with self.db._conn() as conn:
            conn.execute("""
                INSERT INTO portfolio_positions
                (market_id, market_name, outcome, shares, entry_price, current_price, entry_time, signal_id, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open')
            """, (
                signal.market_id,
                signal.market_name,
                signal.recommended_outcome.value,
                shares,
                price,
                price,
                datetime.utcnow().isoformat(),
                signal.id,
            ))
            
            # Update portfolio cash
            conn.execute("""
                UPDATE portfolio SET 
                    cash = cash - ?,
                    trades_today = trades_today + 1,
                    last_updated = ?
                WHERE id = 1
            """, (size_usd, datetime.utcnow().isoformat()))
        
        logger.info(f"Paper trade: {signal.market_name} - {signal.recommended_side.value} {shares:.2f} shares @ {price:.2f}")
        
        return ExecutionResult(
            success=True,
            signal_id=signal.id,
            mode=ExecutionMode.PAPER,
            market_id=signal.market_id,
            side=signal.recommended_side,
            outcome=signal.recommended_outcome,
            size_usd=size_usd,
            entry_price=price,
        )
    
    async def _execute_live(
        self,
        signal: Signal,
        size_usd: float,
        price: float
    ) -> ExecutionResult:
        """
        Live trade execution via Polymarket CLOB API.
        
        NOTE: This requires:
        1. Polymarket API credentials
        2. Funded wallet
        3. Proper order signing
        
        The actual implementation would use the py-clob-client library.
        """
        if not self._api_key or not self._api_secret:
            return ExecutionResult(
                success=False,
                signal_id=signal.id,
                mode=ExecutionMode.LIVE,
                error="API credentials not configured"
            )
        
        # TODO: Implement actual CLOB order placement
        # This would use the official Polymarket Python client:
        # from py_clob_client.client import ClobClient
        # 
        # client = ClobClient(
        #     host="https://clob.polymarket.com",
        #     key=self._api_key,
        #     chain_id=137,  # Polygon
        # )
        # 
        # order = client.create_and_post_order(
        #     token_id=...,
        #     side="BUY",
        #     price=price,
        #     size=size_usd / price,
        # )
        
        return ExecutionResult(
            success=False,
            signal_id=signal.id,
            mode=ExecutionMode.LIVE,
            error="Live trading not yet implemented"
        )
    
    async def close_position(
        self,
        position_id: int,
        reason: str = "manual"
    ) -> ExecutionResult:
        """Close an open position."""
        with self.db._conn() as conn:
            row = conn.execute(
                "SELECT * FROM portfolio_positions WHERE id = ? AND status = 'open'",
                (position_id,)
            ).fetchone()
            
            if not row:
                return ExecutionResult(
                    success=False,
                    signal_id="",
                    mode=self.mode,
                    error="Position not found or already closed"
                )
            
            # Get current price
            market_id = row["market_id"]
            outcome = Outcome(row["outcome"])
            current_price = await self.client.get_current_price(market_id, outcome)
            
            if current_price is None:
                return ExecutionResult(
                    success=False,
                    signal_id=row["signal_id"] or "",
                    mode=self.mode,
                    error="Could not fetch current price"
                )
            
            # Calculate P&L
            shares = row["shares"]
            entry_price = row["entry_price"]
            exit_value = shares * current_price
            entry_value = shares * entry_price
            pnl = exit_value - entry_value
            
            # Update position
            conn.execute("""
                UPDATE portfolio_positions SET
                    status = 'closed',
                    exit_price = ?,
                    exit_time = ?,
                    pnl = ?
                WHERE id = ?
            """, (current_price, datetime.utcnow().isoformat(), pnl, position_id))
            
            # Update portfolio
            conn.execute("""
                UPDATE portfolio SET
                    cash = cash + ?,
                    realized_pnl = realized_pnl + ?,
                    total_pnl = total_pnl + ?,
                    last_updated = ?
                WHERE id = 1
            """, (exit_value, pnl, pnl, datetime.utcnow().isoformat()))
            
            # Update peak if new high
            portfolio = dict(conn.execute("SELECT * FROM portfolio WHERE id = 1").fetchone())
            total_value = portfolio["cash"] + portfolio["positions_value"]
            if total_value > portfolio["peak_value"]:
                conn.execute("UPDATE portfolio SET peak_value = ? WHERE id = 1", (total_value,))
        
        logger.info(f"Closed position {position_id}: P&L ${pnl:+,.2f}")
        
        return ExecutionResult(
            success=True,
            signal_id=row["signal_id"] or "",
            mode=self.mode,
            market_id=market_id,
            side=Side.SELL,
            outcome=outcome,
            size_usd=exit_value,
            entry_price=current_price,
        )
    
    async def update_positions(self):
        """Update all open position prices and P&L."""
        with self.db._conn() as conn:
            positions = conn.execute(
                "SELECT * FROM portfolio_positions WHERE status = 'open'"
            ).fetchall()
            
            total_value = 0
            total_unrealized = 0
            
            for pos in positions:
                market_id = pos["market_id"]
                outcome = Outcome(pos["outcome"])
                
                current_price = await self.client.get_current_price(market_id, outcome)
                if current_price is None:
                    current_price = pos["current_price"]  # Keep old price
                
                shares = pos["shares"]
                entry_price = pos["entry_price"]
                current_value = shares * current_price
                unrealized_pnl = current_value - (shares * entry_price)
                
                total_value += current_value
                total_unrealized += unrealized_pnl
                
                # Update position
                conn.execute("""
                    UPDATE portfolio_positions SET current_price = ?
                    WHERE id = ?
                """, (current_price, pos["id"]))
                
                # Check stop loss / take profit
                roi = (current_price - entry_price) / entry_price
                if roi <= -config.stop_loss_pct:
                    logger.warning(f"Stop loss triggered for position {pos['id']}")
                    # Would close position here
                elif roi >= config.take_profit_pct:
                    logger.info(f"Take profit triggered for position {pos['id']}")
                    # Would close position here
            
            # Update portfolio
            conn.execute("""
                UPDATE portfolio SET
                    positions_value = ?,
                    unrealized_pnl = ?,
                    last_updated = ?
                WHERE id = 1
            """, (total_value, total_unrealized, datetime.utcnow().isoformat()))
    
    def get_open_positions(self) -> list[dict]:
        """Get all open positions."""
        with self.db._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM portfolio_positions WHERE status = 'open' ORDER BY entry_time DESC"
            ).fetchall()
            return [dict(r) for r in rows]
    
    def get_portfolio_summary(self) -> dict:
        """Get portfolio summary."""
        portfolio = self.db.get_portfolio()
        positions = self.get_open_positions()
        
        return {
            **portfolio,
            "total_value": portfolio.get("cash", 0) + portfolio.get("positions_value", 0),
            "open_positions_count": len(positions),
            "positions": positions,
        }
    
    def reset_daily_stats(self):
        """Reset daily tracking (call at midnight)."""
        self.db.update_portfolio(
            daily_pnl=0,
            trades_today=0
        )

"""
Main monitoring service that ties everything together.
"""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional, Callable

from ..config import config
from ..models.entities import Trade, Signal, SignalStrength
from .polymarket_client import PolymarketClient
from .database import Database
from .notifications import NotificationManager
from ..signals.engine import SignalEngine

logger = logging.getLogger(__name__)


class PolymarketMonitor:
    """
    Main monitoring service.
    
    Responsibilities:
    - Poll for new trades
    - Pass trades to signal engine
    - Send notifications for signals
    - Track performance
    """
    
    def __init__(
        self,
        on_signal: Optional[Callable[[Signal], None]] = None,
        on_trade: Optional[Callable[[Trade], None]] = None,
    ):
        self.client = PolymarketClient()
        self.db = Database()
        self.notifications = NotificationManager()
        self.signal_engine = SignalEngine(self.client, self.db)
        
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._last_poll = datetime.utcnow()
        
        # Callbacks
        self.on_signal = on_signal
        self.on_trade = on_trade
        
        # Stats
        self.trades_processed = 0
        self.signals_generated = 0
        self.start_time: Optional[datetime] = None
    
    async def start(self):
        """Start the monitoring service."""
        if self._running:
            logger.warning("Monitor already running")
            return
        
        logger.info("Starting Polymarket Monitor...")
        
        # Initialize signal engine (loads smart traders)
        await self.signal_engine.initialize()
        
        self._running = True
        self.start_time = datetime.utcnow()
        self._task = asyncio.create_task(self._polling_loop())
        
        logger.info(f"Monitor started, polling every {config.poll_interval_seconds}s")
        await self.notifications.telegram.send_alert(
            "Monitor Started",
            f"Tracking trades ≥${config.min_trade_size:,.0f}\n"
            f"Whale threshold: ${config.whale_threshold:,.0f}",
            "success"
        )
    
    async def stop(self):
        """Stop the monitoring service."""
        self._running = False
        
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        
        await self.client.close()
        await self.notifications.close()
        
        logger.info("Monitor stopped")
    
    async def _polling_loop(self):
        """Main polling loop."""
        while self._running:
            try:
                await self._poll_once()
            except Exception as e:
                logger.error(f"Polling error: {e}", exc_info=True)
            
            await asyncio.sleep(config.poll_interval_seconds)
    
    async def _poll_once(self):
        """Single poll iteration."""
        logger.debug("Polling for trades...")
        
        # Fetch recent trades
        trades = await self.client.get_recent_trades(
            limit=500,
            min_size=config.min_trade_size
        )
        
        if not trades:
            logger.debug("No trades found")
            return
        
        # Filter to new trades
        new_trades = [t for t in trades if not self.db.trade_exists(t.id)]
        
        if not new_trades:
            logger.debug("No new trades")
            return
        
        logger.info(f"Processing {len(new_trades)} new trades")
        
        # Process each trade
        for trade in new_trades:
            await self._process_trade(trade)
        
        self._last_poll = datetime.utcnow()
    
    async def _process_trade(self, trade: Trade):
        """Process a single trade."""
        self.trades_processed += 1
        
        # Callback
        if self.on_trade:
            try:
                self.on_trade(trade)
            except Exception as e:
                logger.error(f"on_trade callback error: {e}")
        
        # Process through signal engine
        signal = await self.signal_engine.process_trade(trade)
        
        if signal:
            await self._handle_signal(signal)
        
        # Send whale alerts for large trades (even without signal)
        if trade.size_usd >= config.whale_threshold:
            trader_stats = self.db.get_trader_stats(trade.trader_address)
            await self.notifications.send_whale_alert(trade, trader_stats)
    
    async def _handle_signal(self, signal: Signal):
        """Handle a generated signal."""
        self.signals_generated += 1
        
        logger.info(
            f"Signal generated: {signal.strength.value} - {signal.market_name} - "
            f"{signal.recommended_side.value} {signal.recommended_outcome.value}"
        )
        
        # Send notifications
        await self.notifications.send_signal(signal)
        
        # Callback
        if self.on_signal:
            try:
                self.on_signal(signal)
            except Exception as e:
                logger.error(f"on_signal callback error: {e}")
    
    def get_status(self) -> dict:
        """Get monitor status."""
        uptime = (datetime.utcnow() - self.start_time).total_seconds() if self.start_time else 0
        
        return {
            "running": self._running,
            "uptime_seconds": uptime,
            "uptime_human": str(timedelta(seconds=int(uptime))),
            "trades_processed": self.trades_processed,
            "signals_generated": self.signals_generated,
            "last_poll": self._last_poll.isoformat() if self._last_poll else None,
            "smart_traders_tracked": len(self.signal_engine._smart_traders),
            "config": {
                "min_trade_size": config.min_trade_size,
                "whale_threshold": config.whale_threshold,
                "poll_interval": config.poll_interval_seconds,
            }
        }
    
    async def manual_refresh_traders(self):
        """Manually trigger smart trader refresh."""
        await self.signal_engine._refresh_smart_traders()
    
    async def analyze_trader(self, wallet: str) -> dict:
        """Analyze a specific trader."""
        stats = await self.client.analyze_trader(wallet)
        self.db.save_trader_stats(stats)
        
        return {
            "address": stats.address,
            "is_smart_money": stats.is_smart_money,
            "win_rate": stats.win_rate,
            "roi": stats.roi,
            "total_volume": stats.total_volume,
            "total_pnl": stats.total_pnl,
            "markets_won": stats.markets_won,
            "markets_lost": stats.markets_lost,
            "account_age_days": stats.account_age_days,
            "category_stats": stats.category_stats,
        }


async def run_monitor():
    """Run the monitor as a standalone service."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )
    
    monitor = PolymarketMonitor()
    
    try:
        await monitor.start()
        
        # Keep running
        while True:
            await asyncio.sleep(60)
            status = monitor.get_status()
            logger.info(
                f"Status: {status['trades_processed']} trades, "
                f"{status['signals_generated']} signals, "
                f"{status['smart_traders_tracked']} smart traders"
            )
    except KeyboardInterrupt:
        logger.info("Shutting down...")
    finally:
        await monitor.stop()


if __name__ == "__main__":
    asyncio.run(run_monitor())

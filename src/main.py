"""
Polymarket Trader - Main Entry Point

A smart money tracking and signal generation system for Polymarket.
"""
import asyncio
import logging
import signal
import sys
from datetime import datetime
from typing import Optional

from .config import config
from .services.monitor import PolymarketMonitor
from .services.database import Database
from .services.notifications import NotificationManager
from .execution.executor import TradeExecutor, ExecutionMode
from .models.entities import Signal, Trade

logger = logging.getLogger(__name__)


class PolymarketTrader:
    """
    Main application class.
    
    Combines monitoring, signal generation, and execution.
    """
    
    def __init__(
        self,
        execution_mode: ExecutionMode = ExecutionMode.PAPER,
        auto_execute: bool = False,
        min_signal_strength: str = "moderate"
    ):
        self.execution_mode = execution_mode
        self.auto_execute = auto_execute
        self.min_signal_strength = min_signal_strength
        
        self.monitor = PolymarketMonitor(
            on_signal=self._on_signal,
            on_trade=self._on_trade
        )
        self.executor = TradeExecutor(mode=execution_mode, db=self.monitor.db)
        self.db = self.monitor.db
        
        self._running = False
    
    async def start(self):
        """Start the trader."""
        logger.info(f"Starting Polymarket Trader in {self.execution_mode.value} mode")
        
        self._running = True
        await self.monitor.start()
        
        # Start position update loop
        asyncio.create_task(self._position_update_loop())
    
    async def stop(self):
        """Stop the trader."""
        self._running = False
        await self.monitor.stop()
        logger.info("Polymarket Trader stopped")
    
    def _on_signal(self, signal: Signal):
        """Handle new signal."""
        strength_order = ["weak", "moderate", "strong", "very_strong"]
        min_idx = strength_order.index(self.min_signal_strength)
        sig_idx = strength_order.index(signal.strength.value)
        
        if sig_idx < min_idx:
            logger.debug(f"Signal below minimum strength: {signal.strength.value}")
            return
        
        if self.auto_execute:
            asyncio.create_task(self._execute_signal(signal))
    
    def _on_trade(self, trade: Trade):
        """Handle new trade (for logging/tracking)."""
        pass
    
    async def _execute_signal(self, signal: Signal):
        """Execute a signal."""
        result = await self.executor.execute_signal(signal)
        logger.info(f"Execution result: {result.summary}")
    
    async def _position_update_loop(self):
        """Periodically update position prices."""
        while self._running:
            try:
                await self.executor.update_positions()
            except Exception as e:
                logger.error(f"Position update error: {e}")
            
            await asyncio.sleep(60)  # Update every minute
    
    def get_status(self) -> dict:
        """Get full system status."""
        monitor_status = self.monitor.get_status()
        portfolio = self.executor.get_portfolio_summary()
        
        return {
            "mode": self.execution_mode.value,
            "auto_execute": self.auto_execute,
            "min_signal_strength": self.min_signal_strength,
            "monitor": monitor_status,
            "portfolio": portfolio,
        }


async def main():
    """Main entry point."""
    import argparse
    
    parser = argparse.ArgumentParser(description="Polymarket Smart Money Trader")
    parser.add_argument(
        "--mode", 
        choices=["manual", "paper", "live"],
        default="paper",
        help="Execution mode"
    )
    parser.add_argument(
        "--auto-execute",
        action="store_true",
        help="Automatically execute signals"
    )
    parser.add_argument(
        "--min-strength",
        choices=["weak", "moderate", "strong", "very_strong"],
        default="moderate",
        help="Minimum signal strength to act on"
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging"
    )
    
    args = parser.parse_args()
    
    # Setup logging
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )
    
    # Create trader
    trader = PolymarketTrader(
        execution_mode=ExecutionMode(args.mode),
        auto_execute=args.auto_execute,
        min_signal_strength=args.min_strength
    )
    
    # Handle shutdown
    def shutdown_handler(signum, frame):
        logger.info("Shutdown signal received")
        asyncio.create_task(trader.stop())
        sys.exit(0)
    
    signal.signal(signal.SIGINT, shutdown_handler)
    signal.signal(signal.SIGTERM, shutdown_handler)
    
    # Start
    try:
        await trader.start()
        
        # Keep running
        while True:
            await asyncio.sleep(300)  # Status every 5 minutes
            status = trader.get_status()
            
            portfolio = status["portfolio"]
            monitor = status["monitor"]
            
            logger.info(
                f"Status: {monitor['trades_processed']} trades | "
                f"{monitor['signals_generated']} signals | "
                f"Portfolio: ${portfolio.get('total_value', 0):,.2f} | "
                f"P&L: ${portfolio.get('total_pnl', 0):+,.2f}"
            )
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
    finally:
        await trader.stop()


if __name__ == "__main__":
    asyncio.run(main())

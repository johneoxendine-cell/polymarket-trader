"""
Historical data collector for backtesting.

Fetches and stores historical trades and trader data.
"""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

from ..config import config
from ..models.entities import Trade, TraderStats
from .polymarket_client import PolymarketClient
from .database import Database

logger = logging.getLogger(__name__)


class DataCollector:
    """
    Collects historical data from Polymarket for backtesting.
    
    Data collected:
    - Historical trades (large trades)
    - Trader statistics
    - Market resolutions
    """
    
    def __init__(
        self,
        db: Optional[Database] = None,
        client: Optional[PolymarketClient] = None
    ):
        self.db = db or Database()
        self.client = client or PolymarketClient()
    
    async def collect_recent_trades(
        self,
        days: int = 30,
        min_size: float = None
    ) -> int:
        """
        Collect recent large trades.
        
        Returns number of new trades collected.
        """
        min_size = min_size or config.min_trade_size
        logger.info(f"Collecting trades from last {days} days (min ${min_size:,.0f})...")
        
        total_new = 0
        
        # Fetch in batches
        trades = await self.client.get_recent_trades(
            limit=500,
            min_size=min_size
        )
        
        for trade in trades:
            if self.db.save_trade(trade):
                total_new += 1
        
        logger.info(f"Collected {total_new} new trades")
        return total_new
    
    async def collect_leaderboard_traders(
        self,
        limit: int = 200
    ) -> int:
        """
        Collect and analyze top traders from leaderboard.
        
        Returns number of smart traders found.
        """
        logger.info(f"Analyzing top {limit} traders from leaderboard...")
        
        leaderboard = await self.client.get_leaderboard(limit=limit)
        
        smart_count = 0
        
        for i, entry in enumerate(leaderboard):
            wallet = entry.get("proxyWallet", entry.get("userAddress", "")).lower()
            if not wallet:
                continue
            
            # Analyze trader
            stats = await self.client.analyze_trader(wallet)
            self.db.save_trader_stats(stats)
            
            if stats.is_smart_money:
                smart_count += 1
                logger.debug(
                    f"Smart trader {i+1}: {wallet[:10]}... "
                    f"WR={stats.win_rate:.1%} ROI={stats.roi:.1%}"
                )
            
            # Rate limit
            if (i + 1) % 10 == 0:
                logger.info(f"Analyzed {i+1}/{limit} traders...")
                await asyncio.sleep(1)
        
        logger.info(f"Found {smart_count} smart traders out of {limit}")
        return smart_count
    
    async def collect_trader_history(
        self,
        wallet: str,
        limit: int = 500
    ) -> int:
        """
        Collect all trades for a specific trader.
        
        Returns number of trades collected.
        """
        wallet = wallet.lower()
        logger.info(f"Collecting trades for {wallet[:10]}...")
        
        trades = await self.client.get_trader_trades(wallet, limit=limit)
        
        new_count = 0
        for trade in trades:
            if self.db.save_trade(trade):
                new_count += 1
        
        logger.info(f"Collected {new_count} new trades for trader")
        return new_count
    
    async def collect_smart_trader_histories(self) -> int:
        """
        Collect trade histories for all known smart traders.
        
        Returns total new trades collected.
        """
        smart_traders = self.db.get_smart_money_traders()
        logger.info(f"Collecting histories for {len(smart_traders)} smart traders...")
        
        total_new = 0
        
        for i, stats in enumerate(smart_traders):
            new = await self.collect_trader_history(stats.address)
            total_new += new
            
            if (i + 1) % 10 == 0:
                logger.info(f"Processed {i+1}/{len(smart_traders)} traders...")
                await asyncio.sleep(0.5)
        
        logger.info(f"Total new trades collected: {total_new}")
        return total_new
    
    async def refresh_market_resolutions(self) -> int:
        """
        Check for market resolutions and update database.
        
        Returns number of markets updated.
        """
        # Get unique markets from trades
        with self.db._conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT market_id FROM trades"
            ).fetchall()
            market_ids = [r["market_id"] for r in rows]
        
        logger.info(f"Checking {len(market_ids)} markets for resolutions...")
        
        updated = 0
        
        for market_id in market_ids:
            market = await self.client.get_market(market_id)
            
            if market and market.is_resolved:
                # Update market in cache
                with self.db._conn() as conn:
                    conn.execute("""
                        INSERT OR REPLACE INTO markets
                        (id, condition_id, question, slug, category, end_date,
                         yes_price, no_price, volume, liquidity, status,
                         resolved_outcome, resolution_time, last_updated)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        market.id,
                        market.condition_id,
                        market.question,
                        market.slug,
                        market.category,
                        market.end_date.isoformat() if market.end_date else None,
                        market.yes_price,
                        market.no_price,
                        market.volume,
                        market.liquidity,
                        market.status.value,
                        market.resolved_outcome.value if market.resolved_outcome else None,
                        market.resolution_time.isoformat() if market.resolution_time else None,
                        datetime.utcnow().isoformat(),
                    ))
                updated += 1
            
            await asyncio.sleep(0.1)
        
        logger.info(f"Updated {updated} market resolutions")
        return updated
    
    async def full_collection(
        self,
        trade_days: int = 30,
        leaderboard_limit: int = 200
    ) -> dict:
        """
        Run full data collection pipeline.
        
        Returns summary of what was collected.
        """
        logger.info("Starting full data collection...")
        
        results = {
            "trades_collected": 0,
            "smart_traders_found": 0,
            "trader_histories": 0,
            "markets_updated": 0,
        }
        
        # Step 1: Collect recent large trades
        results["trades_collected"] = await self.collect_recent_trades(days=trade_days)
        
        # Step 2: Analyze leaderboard traders
        results["smart_traders_found"] = await self.collect_leaderboard_traders(
            limit=leaderboard_limit
        )
        
        # Step 3: Collect smart trader histories
        results["trader_histories"] = await self.collect_smart_trader_histories()
        
        # Step 4: Check market resolutions
        results["markets_updated"] = await self.refresh_market_resolutions()
        
        logger.info(f"Collection complete: {results}")
        return results
    
    def get_data_summary(self) -> dict:
        """Get summary of collected data."""
        with self.db._conn() as conn:
            trade_count = conn.execute(
                "SELECT COUNT(*) as cnt FROM trades"
            ).fetchone()["cnt"]
            
            trader_count = conn.execute(
                "SELECT COUNT(*) as cnt FROM trader_stats"
            ).fetchone()["cnt"]
            
            smart_count = conn.execute(
                "SELECT COUNT(*) as cnt FROM trader_stats WHERE is_smart_money = 1"
            ).fetchone()["cnt"]
            
            market_count = conn.execute(
                "SELECT COUNT(*) as cnt FROM markets"
            ).fetchone()["cnt"]
            
            resolved_count = conn.execute(
                "SELECT COUNT(*) as cnt FROM markets WHERE status = 'resolved'"
            ).fetchone()["cnt"]
            
            oldest_trade = conn.execute(
                "SELECT MIN(timestamp) as ts FROM trades"
            ).fetchone()["ts"]
            
            newest_trade = conn.execute(
                "SELECT MAX(timestamp) as ts FROM trades"
            ).fetchone()["ts"]
        
        return {
            "trades": trade_count,
            "traders_analyzed": trader_count,
            "smart_traders": smart_count,
            "markets_tracked": market_count,
            "markets_resolved": resolved_count,
            "oldest_trade": oldest_trade,
            "newest_trade": newest_trade,
        }


async def run_collection():
    """Run data collection as standalone script."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )
    
    collector = DataCollector()
    
    print("Current data:")
    print(collector.get_data_summary())
    print()
    
    print("Starting collection...")
    results = await collector.full_collection()
    
    print("\nCollection results:")
    print(results)
    
    print("\nUpdated data:")
    print(collector.get_data_summary())


if __name__ == "__main__":
    asyncio.run(run_collection())

"""
Polymarket API Client with full endpoint coverage.
"""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional, AsyncIterator
import json

import httpx

from ..config import config
from ..models.entities import (
    Trade, Market, Position, TraderStats, ResolvedPosition,
    Side, Outcome, MarketStatus
)

logger = logging.getLogger(__name__)


class RateLimiter:
    """Token bucket rate limiter."""
    
    def __init__(self, rate: float):
        self.rate = rate
        self.tokens = rate
        self.last_update = datetime.now()
        self._lock = asyncio.Lock()
    
    async def acquire(self):
        async with self._lock:
            now = datetime.now()
            elapsed = (now - self.last_update).total_seconds()
            self.tokens = min(self.rate, self.tokens + elapsed * self.rate)
            self.last_update = now
            
            if self.tokens < 1:
                wait = (1 - self.tokens) / self.rate
                await asyncio.sleep(wait)
                self.tokens = 0
            else:
                self.tokens -= 1


class PolymarketClient:
    """
    Full-featured Polymarket API client.
    
    Endpoints used:
    - /trades - Recent trades
    - /activity - User activity
    - /positions - User positions  
    - /leaderboard - Top traders by PnL
    - /markets - Market details
    - /prices - Current prices
    """
    
    def __init__(self):
        self.data_api = config.data_api
        self.gamma_api = config.gamma_api
        self.clob_api = config.clob_api
        
        self._client: Optional[httpx.AsyncClient] = None
        self._rate_limiter = RateLimiter(config.requests_per_second)
    
    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=30.0,
                headers={"Accept": "application/json"}
            )
        return self._client
    
    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()
    
    async def _get(self, url: str, params: dict = None) -> Optional[dict | list]:
        """Make rate-limited GET request."""
        await self._rate_limiter.acquire()
        client = await self._get_client()
        
        try:
            response = await client.get(url, params=params)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as e:
            logger.error(f"API error: {e} - {url}")
            return None
    
    # ==================== TRADES ====================
    
    async def get_recent_trades(
        self, 
        limit: int = 500,
        min_size: Optional[float] = None
    ) -> list[Trade]:
        """Fetch recent trades across all markets."""
        url = f"{self.data_api}/trades"
        data = await self._get(url, {"limit": limit})
        
        if not data:
            return []
        
        trades = []
        for item in data:
            try:
                size = float(item.get("size", 0))
                if min_size and size < min_size:
                    continue
                
                trade = Trade(
                    id=item.get("transactionHash", ""),
                    timestamp=self._parse_timestamp(item.get("timestamp")),
                    trader_address=item.get("proxyWallet", item.get("maker", "")).lower(),
                    market_id=item.get("market", ""),
                    condition_id=item.get("conditionId", ""),
                    side=Side.BUY if item.get("side", "").upper() == "BUY" else Side.SELL,
                    outcome=Outcome.YES if "yes" in item.get("outcome", "").lower() else Outcome.NO,
                    size_usd=size,
                    price=float(item.get("price", 0.5)),
                    market_name=item.get("title"),
                    market_slug=item.get("eventSlug", item.get("slug")),
                    category=self._categorize_market(item.get("eventSlug", ""), item.get("title", ""))
                )
                trades.append(trade)
            except Exception as e:
                logger.debug(f"Failed to parse trade: {e}")
                continue
        
        return trades
    
    async def get_trader_trades(
        self, 
        wallet: str, 
        limit: int = 500
    ) -> list[Trade]:
        """Fetch trades for a specific trader."""
        url = f"{self.data_api}/trades"
        data = await self._get(url, {"user": wallet.lower(), "limit": limit})
        
        if not data:
            return []
        
        trades = []
        for item in data:
            try:
                trade = Trade(
                    id=item.get("transactionHash", ""),
                    timestamp=self._parse_timestamp(item.get("timestamp")),
                    trader_address=wallet.lower(),
                    market_id=item.get("market", ""),
                    condition_id=item.get("conditionId", ""),
                    side=Side.BUY if item.get("side", "").upper() == "BUY" else Side.SELL,
                    outcome=Outcome.YES if "yes" in item.get("outcome", "").lower() else Outcome.NO,
                    size_usd=float(item.get("size", 0)),
                    price=float(item.get("price", 0.5)),
                    market_name=item.get("title"),
                    market_slug=item.get("eventSlug"),
                )
                trades.append(trade)
            except Exception as e:
                continue
        
        return trades
    
    # ==================== POSITIONS ====================
    
    async def get_trader_positions(self, wallet: str) -> list[Position]:
        """Get current positions for a trader."""
        url = f"{self.data_api}/positions"
        data = await self._get(url, {"user": wallet.lower()})
        
        if not data:
            return []
        
        positions = []
        for item in data:
            try:
                pos = Position(
                    trader_address=wallet.lower(),
                    market_id=item.get("market", item.get("conditionId", "")),
                    outcome=Outcome.YES if "yes" in item.get("outcome", "").lower() else Outcome.NO,
                    shares=float(item.get("size", 0)),
                    avg_price=float(item.get("avgPrice", item.get("price", 0))),
                    current_value=float(item.get("currentValue", 0)),
                    realized_pnl=float(item.get("realizedPnl", item.get("cashPnl", 0))),
                    unrealized_pnl=float(item.get("unrealizedPnl", 0)),
                )
                positions.append(pos)
            except Exception as e:
                continue
        
        return positions
    
    async def get_resolved_positions(self, wallet: str) -> list[ResolvedPosition]:
        """
        Get resolved positions for accurate win rate calculation.
        This is the KEY missing piece from the original implementation.
        """
        # First get all positions
        positions = await self.get_trader_positions(wallet)
        
        # Filter to resolved and get market details
        resolved = []
        for pos in positions:
            if pos.realized_pnl != 0:  # Has realized PnL = market resolved or position closed
                market = await self.get_market(pos.market_id)
                if market and market.is_resolved:
                    resolved_pos = ResolvedPosition(
                        trader_address=wallet,
                        market_id=pos.market_id,
                        market_name=market.question,
                        category=market.category,
                        outcome_bet=pos.outcome,
                        winning_outcome=market.resolved_outcome or Outcome.YES,
                        entry_price=pos.avg_price,
                        shares=pos.shares,
                        pnl=pos.realized_pnl,
                        entry_time=datetime.utcnow(),  # Would need trade history for actual
                        resolution_time=market.resolution_time or datetime.utcnow(),
                    )
                    resolved.append(resolved_pos)
        
        return resolved
    
    # ==================== LEADERBOARD ====================
    
    async def get_leaderboard(
        self, 
        limit: int = 100,
        window: str = "all"  # "all", "day", "week", "month"
    ) -> list[dict]:
        """Get top traders by PnL."""
        url = f"{self.data_api}/leaderboard"
        data = await self._get(url, {"limit": limit, "window": window})
        return data or []
    
    async def get_trader_leaderboard_stats(self, wallet: str) -> Optional[dict]:
        """Get a specific trader's leaderboard stats."""
        url = f"{self.data_api}/leaderboard"
        data = await self._get(url, {"user": wallet.lower(), "limit": 1, "window": "all"})
        
        if data and len(data) > 0:
            return data[0]
        return None
    
    # ==================== MARKETS ====================
    
    async def get_market(self, market_id: str) -> Optional[Market]:
        """Get market details."""
        # Try gamma API first
        url = f"{self.gamma_api}/markets/{market_id}"
        data = await self._get(url)
        
        if not data:
            # Try by condition ID
            url = f"{self.gamma_api}/markets"
            results = await self._get(url, {"condition_id": market_id})
            if results and len(results) > 0:
                data = results[0]
        
        if not data:
            return None
        
        try:
            status = MarketStatus.ACTIVE
            if data.get("closed"):
                status = MarketStatus.CLOSED
            if data.get("resolved"):
                status = MarketStatus.RESOLVED
            
            resolved_outcome = None
            if data.get("resolutionSource"):
                resolved_outcome = Outcome.YES if data.get("outcome") == "Yes" else Outcome.NO
            
            return Market(
                id=data.get("id", market_id),
                condition_id=data.get("conditionId", ""),
                question=data.get("question", data.get("title", "")),
                slug=data.get("slug", ""),
                category=self._categorize_market(data.get("slug", ""), data.get("question", "")),
                end_date=self._parse_timestamp(data.get("endDate")),
                yes_price=float(data.get("outcomePrices", [0.5, 0.5])[0]),
                no_price=float(data.get("outcomePrices", [0.5, 0.5])[1]) if len(data.get("outcomePrices", [])) > 1 else 0.5,
                volume=float(data.get("volume", 0)),
                liquidity=float(data.get("liquidity", 0)),
                status=status,
                resolved_outcome=resolved_outcome,
                resolution_time=self._parse_timestamp(data.get("resolutionDate")),
            )
        except Exception as e:
            logger.error(f"Failed to parse market {market_id}: {e}")
            return None
    
    async def get_active_markets(self, limit: int = 100) -> list[Market]:
        """Get active markets sorted by volume."""
        url = f"{self.gamma_api}/markets"
        data = await self._get(url, {
            "active": True,
            "closed": False,
            "limit": limit,
            "order": "volume",
            "ascending": False
        })
        
        if not data:
            return []
        
        markets = []
        for item in data:
            market = await self.get_market(item.get("id"))
            if market:
                markets.append(market)
        
        return markets
    
    # ==================== PRICES ====================
    
    async def get_current_price(self, market_id: str, outcome: Outcome) -> Optional[float]:
        """Get current price for a market outcome."""
        market = await self.get_market(market_id)
        if not market:
            return None
        return market.yes_price if outcome == Outcome.YES else market.no_price
    
    async def get_price_history(
        self, 
        market_id: str, 
        interval: str = "1h",
        limit: int = 100
    ) -> list[dict]:
        """Get price history for backtesting."""
        url = f"{self.clob_api}/prices-history"
        data = await self._get(url, {
            "market": market_id,
            "interval": interval,
            "limit": limit
        })
        return data or []
    
    # ==================== ORDERBOOK ====================
    
    async def get_orderbook(self, token_id: str) -> Optional[dict]:
        """Get orderbook depth for liquidity analysis."""
        url = f"{self.clob_api}/book"
        data = await self._get(url, {"token_id": token_id})
        return data
    
    # ==================== TRADER ANALYSIS ====================
    
    async def analyze_trader(self, wallet: str) -> TraderStats:
        """
        Comprehensive trader analysis with ACTUAL win rate from resolved positions.
        This replaces the broken win rate calculation in the original.
        """
        stats = TraderStats(address=wallet.lower())
        
        # Get leaderboard stats (volume, PnL)
        lb_stats = await self.get_trader_leaderboard_stats(wallet)
        if lb_stats:
            stats.total_volume = float(lb_stats.get("volume", lb_stats.get("vol", 0)))
            stats.total_pnl = float(lb_stats.get("pnl", 0))
            stats.markets_traded = int(lb_stats.get("markets_traded", lb_stats.get("marketsTraded", 0)))
        
        # Get trade history for first/last trade
        trades = await self.get_trader_trades(wallet, limit=500)
        if trades:
            stats.total_trades = len(trades)
            stats.first_trade = min(t.timestamp for t in trades)
            stats.last_trade = max(t.timestamp for t in trades)
            stats.avg_trade_size = sum(t.size_usd for t in trades) / len(trades)
        
        # Get resolved positions for REAL win rate
        resolved = await self.get_resolved_positions(wallet)
        if resolved:
            stats.markets_won = sum(1 for p in resolved if p.won)
            stats.markets_lost = len(resolved) - stats.markets_won
            
            total_resolved = stats.markets_won + stats.markets_lost
            if total_resolved > 0:
                stats.win_rate = stats.markets_won / total_resolved
            
            # Calculate ROI from resolved positions
            total_cost = sum(p.shares * p.entry_price for p in resolved)
            total_pnl = sum(p.pnl for p in resolved)
            if total_cost > 0:
                stats.roi = total_pnl / total_cost
            
            # Category breakdown
            category_results = {}
            for p in resolved:
                if p.category not in category_results:
                    category_results[p.category] = {"won": 0, "lost": 0, "pnl": 0}
                if p.won:
                    category_results[p.category]["won"] += 1
                else:
                    category_results[p.category]["lost"] += 1
                category_results[p.category]["pnl"] += p.pnl
            stats.category_stats = category_results
        
        stats.last_updated = datetime.utcnow()
        return stats
    
    # ==================== HELPERS ====================
    
    def _parse_timestamp(self, ts) -> Optional[datetime]:
        """Parse various timestamp formats."""
        if not ts:
            return None
        try:
            if isinstance(ts, (int, float)):
                # Unix timestamp (seconds or milliseconds)
                if ts > 1e12:
                    ts = ts / 1000
                return datetime.fromtimestamp(ts)
            elif isinstance(ts, str):
                # ISO format
                return datetime.fromisoformat(ts.replace("Z", "+00:00").replace("+00:00", ""))
        except:
            pass
        return None
    
    def _categorize_market(self, slug: str, title: str) -> str:
        """Categorize market by content."""
        slug = (slug or "").lower()
        title = (title or "").lower()
        combined = f"{slug} {title}"
        
        if any(x in combined for x in ["nba", "nfl", "mlb", "nhl", "ufc", "tennis", "vs.", "game", "match", "championship"]):
            return "sports"
        if any(x in combined for x in ["bitcoin", "btc", "eth", "crypto", "token", "coin"]):
            return "crypto"
        if any(x in combined for x in ["trump", "biden", "election", "president", "congress", "senate", "governor", "vote"]):
            return "politics"
        if any(x in combined for x in ["fed", "rate", "inflation", "gdp", "economic", "jobs", "unemployment"]):
            return "economics"
        if any(x in combined for x in ["ai", "gpt", "openai", "tech", "apple", "google", "meta"]):
            return "tech"
        return "other"

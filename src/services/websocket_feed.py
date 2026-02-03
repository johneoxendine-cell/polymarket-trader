"""
WebSocket feed for real-time Polymarket data.

Replaces polling with live trade stream for minimal latency.
"""
import asyncio
import json
import logging
from datetime import datetime
from typing import Optional, Callable, Any
import websockets
from websockets.exceptions import ConnectionClosed

from ..config import config
from ..models.entities import Trade, Side, Outcome

logger = logging.getLogger(__name__)


class PolymarketWebSocket:
    """
    Real-time WebSocket feed from Polymarket.
    
    Connects to the CLOB WebSocket for live trade updates.
    Falls back to polling if WebSocket fails.
    """
    
    # Polymarket WebSocket endpoints
    WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    WS_USER_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/user"
    
    def __init__(
        self,
        on_trade: Optional[Callable[[Trade], Any]] = None,
        on_price_change: Optional[Callable[[str, float, float], Any]] = None,
        min_trade_size: float = None
    ):
        self.on_trade = on_trade
        self.on_price_change = on_price_change
        self.min_trade_size = min_trade_size or config.min_trade_size
        
        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._running = False
        self._reconnect_delay = 1
        self._max_reconnect_delay = 60
        self._subscribed_markets: set[str] = set()
        
        # Stats
        self.messages_received = 0
        self.trades_received = 0
        self.last_message_time: Optional[datetime] = None
        self.connected_since: Optional[datetime] = None
    
    async def connect(self):
        """Connect to WebSocket and start listening."""
        self._running = True
        
        while self._running:
            try:
                await self._connect_and_listen()
            except ConnectionClosed as e:
                logger.warning(f"WebSocket connection closed: {e}")
            except Exception as e:
                logger.error(f"WebSocket error: {e}")
            
            if self._running:
                logger.info(f"Reconnecting in {self._reconnect_delay}s...")
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2, 
                    self._max_reconnect_delay
                )
    
    async def _connect_and_listen(self):
        """Establish connection and process messages."""
        logger.info(f"Connecting to {self.WS_URL}...")
        
        async with websockets.connect(
            self.WS_URL,
            ping_interval=30,
            ping_timeout=10,
            close_timeout=5
        ) as ws:
            self._ws = ws
            self._reconnect_delay = 1  # Reset on successful connect
            self.connected_since = datetime.utcnow()
            
            logger.info("WebSocket connected")
            
            # Subscribe to all market activity
            await self._subscribe_all_markets()
            
            # Process messages
            async for message in ws:
                await self._handle_message(message)
    
    async def _subscribe_all_markets(self):
        """Subscribe to trade feed."""
        # Subscribe to the global trade channel
        subscribe_msg = {
            "type": "subscribe",
            "channel": "trades",
            "markets": []  # Empty = all markets
        }
        
        if self._ws:
            await self._ws.send(json.dumps(subscribe_msg))
            logger.info("Subscribed to global trade feed")
    
    async def subscribe_market(self, market_id: str):
        """Subscribe to a specific market."""
        if market_id in self._subscribed_markets:
            return
        
        subscribe_msg = {
            "type": "subscribe", 
            "channel": "market",
            "market": market_id
        }
        
        if self._ws:
            await self._ws.send(json.dumps(subscribe_msg))
            self._subscribed_markets.add(market_id)
            logger.debug(f"Subscribed to market {market_id}")
    
    async def _handle_message(self, raw_message: str):
        """Process incoming WebSocket message."""
        self.messages_received += 1
        self.last_message_time = datetime.utcnow()
        
        try:
            data = json.loads(raw_message)
        except json.JSONDecodeError:
            logger.warning(f"Invalid JSON: {raw_message[:100]}")
            return
        
        msg_type = data.get("type", data.get("event"))
        
        if msg_type == "trade" or msg_type == "trades":
            await self._handle_trade(data)
        elif msg_type == "price_change":
            await self._handle_price_change(data)
        elif msg_type == "book":
            pass  # Order book update, ignore for now
        elif msg_type == "error":
            logger.error(f"WebSocket error: {data}")
        elif msg_type in ("subscribed", "pong", "connected"):
            logger.debug(f"WS: {msg_type}")
        else:
            logger.debug(f"Unknown message type: {msg_type}")
    
    async def _handle_trade(self, data: dict):
        """Process trade message."""
        trades = data.get("trades", [data] if "maker" in data else [])
        
        for trade_data in trades:
            try:
                size = float(trade_data.get("size", trade_data.get("amount", 0)))
                
                # Filter by size
                if size < self.min_trade_size:
                    continue
                
                self.trades_received += 1
                
                trade = Trade(
                    id=trade_data.get("id", trade_data.get("tradeId", "")),
                    timestamp=self._parse_timestamp(trade_data.get("timestamp", trade_data.get("matchTime"))),
                    trader_address=trade_data.get("maker", trade_data.get("taker", "")).lower(),
                    market_id=trade_data.get("market", trade_data.get("asset_id", "")),
                    condition_id=trade_data.get("conditionId", ""),
                    side=Side.BUY if trade_data.get("side", "").upper() == "BUY" else Side.SELL,
                    outcome=Outcome.YES if "yes" in str(trade_data.get("outcome", "")).lower() else Outcome.NO,
                    size_usd=size,
                    price=float(trade_data.get("price", 0.5)),
                    market_name=trade_data.get("title", trade_data.get("question")),
                    market_slug=trade_data.get("slug", trade_data.get("eventSlug")),
                )
                
                if self.on_trade:
                    # Run callback (might be async)
                    result = self.on_trade(trade)
                    if asyncio.iscoroutine(result):
                        await result
                        
            except Exception as e:
                logger.error(f"Error parsing trade: {e}")
    
    async def _handle_price_change(self, data: dict):
        """Process price change message."""
        if not self.on_price_change:
            return
        
        try:
            market_id = data.get("market", data.get("asset_id"))
            yes_price = float(data.get("yes", data.get("price", 0.5)))
            no_price = 1 - yes_price
            
            result = self.on_price_change(market_id, yes_price, no_price)
            if asyncio.iscoroutine(result):
                await result
                
        except Exception as e:
            logger.error(f"Error parsing price change: {e}")
    
    def _parse_timestamp(self, ts) -> datetime:
        """Parse timestamp from various formats."""
        if not ts:
            return datetime.utcnow()
        
        try:
            if isinstance(ts, (int, float)):
                if ts > 1e12:
                    ts = ts / 1000
                return datetime.fromtimestamp(ts)
            elif isinstance(ts, str):
                return datetime.fromisoformat(ts.replace("Z", "+00:00").replace("+00:00", ""))
        except:
            pass
        
        return datetime.utcnow()
    
    async def disconnect(self):
        """Disconnect from WebSocket."""
        self._running = False
        
        if self._ws:
            await self._ws.close()
            self._ws = None
        
        logger.info("WebSocket disconnected")
    
    def get_stats(self) -> dict:
        """Get connection statistics."""
        uptime = None
        if self.connected_since:
            uptime = (datetime.utcnow() - self.connected_since).total_seconds()
        
        return {
            "connected": self._ws is not None and not self._ws.closed,
            "connected_since": self.connected_since.isoformat() if self.connected_since else None,
            "uptime_seconds": uptime,
            "messages_received": self.messages_received,
            "trades_received": self.trades_received,
            "last_message": self.last_message_time.isoformat() if self.last_message_time else None,
            "subscribed_markets": len(self._subscribed_markets),
        }


class HybridFeed:
    """
    Hybrid feed that uses WebSocket with polling fallback.
    
    If WebSocket fails or misses data, polling fills the gaps.
    """
    
    def __init__(
        self,
        on_trade: Callable[[Trade], Any],
        min_trade_size: float = None,
        poll_interval: int = None
    ):
        self.on_trade = on_trade
        self.min_trade_size = min_trade_size or config.min_trade_size
        self.poll_interval = poll_interval or config.poll_interval_seconds
        
        self._ws_feed = PolymarketWebSocket(
            on_trade=self._handle_ws_trade,
            min_trade_size=self.min_trade_size
        )
        
        self._seen_trades: set[str] = set()
        self._max_seen = 10000
        self._running = False
        
        # Track data source
        self.ws_trades = 0
        self.poll_trades = 0
    
    async def _handle_ws_trade(self, trade: Trade):
        """Handle trade from WebSocket."""
        if trade.id in self._seen_trades:
            return
        
        self._seen_trades.add(trade.id)
        self._trim_seen()
        
        self.ws_trades += 1
        
        result = self.on_trade(trade)
        if asyncio.iscoroutine(result):
            await result
    
    async def _handle_poll_trade(self, trade: Trade):
        """Handle trade from polling (deduped)."""
        if trade.id in self._seen_trades:
            return
        
        self._seen_trades.add(trade.id)
        self._trim_seen()
        
        self.poll_trades += 1
        
        result = self.on_trade(trade)
        if asyncio.iscoroutine(result):
            await result
    
    def _trim_seen(self):
        """Prevent memory leak from seen trades set."""
        if len(self._seen_trades) > self._max_seen:
            # Remove oldest half
            to_remove = list(self._seen_trades)[:self._max_seen // 2]
            for tid in to_remove:
                self._seen_trades.discard(tid)
    
    async def start(self):
        """Start the hybrid feed."""
        self._running = True
        
        # Start WebSocket in background
        ws_task = asyncio.create_task(self._ws_feed.connect())
        
        # Start polling as backup
        poll_task = asyncio.create_task(self._polling_loop())
        
        # Wait for either to fail
        try:
            await asyncio.gather(ws_task, poll_task)
        except asyncio.CancelledError:
            pass
    
    async def _polling_loop(self):
        """Backup polling loop."""
        from .polymarket_client import PolymarketClient
        
        client = PolymarketClient()
        
        while self._running:
            try:
                # Only poll if WS seems unhealthy
                ws_stats = self._ws_feed.get_stats()
                ws_healthy = ws_stats["connected"] and ws_stats.get("last_message")
                
                if ws_healthy:
                    last_msg = datetime.fromisoformat(ws_stats["last_message"])
                    stale = (datetime.utcnow() - last_msg).total_seconds() > 60
                else:
                    stale = True
                
                if stale:
                    logger.debug("WS stale, polling for backup...")
                    trades = await client.get_recent_trades(
                        limit=100,
                        min_size=self.min_trade_size
                    )
                    
                    for trade in trades:
                        await self._handle_poll_trade(trade)
                
            except Exception as e:
                logger.error(f"Polling error: {e}")
            
            await asyncio.sleep(self.poll_interval)
        
        await client.close()
    
    async def stop(self):
        """Stop the hybrid feed."""
        self._running = False
        await self._ws_feed.disconnect()
    
    def get_stats(self) -> dict:
        """Get feed statistics."""
        return {
            "websocket": self._ws_feed.get_stats(),
            "ws_trades": self.ws_trades,
            "poll_trades": self.poll_trades,
            "total_trades": self.ws_trades + self.poll_trades,
            "seen_cache_size": len(self._seen_trades),
        }

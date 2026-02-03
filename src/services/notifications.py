"""
Notification services - Telegram, Discord, etc.
"""
import asyncio
import logging
from typing import Optional
import httpx

from ..config import config
from ..models.entities import Signal, Trade, SignalStrength

logger = logging.getLogger(__name__)


class TelegramNotifier:
    """
    Send trading signals to Telegram.
    
    Features:
    - Rich formatted messages
    - Inline buttons for quick actions
    - Signal strength emoji coding
    """
    
    def __init__(self, bot_token: Optional[str] = None, chat_id: Optional[str] = None):
        self.bot_token = bot_token or config.telegram_bot_token
        self.chat_id = chat_id or config.telegram_chat_id
        self.api_url = f"https://api.telegram.org/bot{self.bot_token}" if self.bot_token else None
        self._client: Optional[httpx.AsyncClient] = None
    
    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=30.0)
        return self._client
    
    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()
    
    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)
    
    async def send_signal(self, signal: Signal) -> bool:
        """Send a trading signal notification."""
        if not self.is_configured:
            logger.warning("Telegram not configured")
            return False
        
        # Format message
        emoji = self._strength_emoji(signal.strength)
        
        message = f"""{emoji} <b>{signal.strength.value.upper()} SIGNAL</b>

<b>{self._escape_html(signal.market_name)}</b>

➡️ <b>{signal.recommended_side.value} {signal.recommended_outcome.value}</b> @ {signal.entry_price:.2f}

<b>Evidence:</b>
• Smart traders: {signal.smart_money_count}
• Avg win rate: {signal.avg_win_rate:.1%}
• Volume: ${signal.total_volume:,.0f}

<b>Position:</b> {signal.suggested_size_pct:.1%} of bankroll
<b>Confidence:</b> {signal.confidence:.0%}

<i>Expires in {config.max_signal_age_minutes} minutes</i>"""

        # Inline keyboard with trade link
        keyboard = {
            "inline_keyboard": [[
                {
                    "text": "🔗 Trade on Polymarket",
                    "url": f"https://polymarket.com/event/{signal.market_slug}"
                }
            ], [
                {
                    "text": "✅ Take Signal",
                    "callback_data": f"take:{signal.id}"
                },
                {
                    "text": "❌ Skip",
                    "callback_data": f"skip:{signal.id}"
                }
            ]]
        }
        
        return await self._send_message(message, keyboard)
    
    async def send_whale_alert(self, trade: Trade, trader_stats=None) -> bool:
        """Send whale trade alert (informational, not a signal)."""
        if not self.is_configured:
            return False
        
        size_emoji = "🐋" if trade.size_usd >= 100000 else "🐳" if trade.size_usd >= 50000 else "🐟"
        
        wr_text = ""
        if trader_stats and trader_stats.win_rate:
            wr_text = f"\n• Trader WR: {trader_stats.win_rate:.1%}"
        
        message = f"""{size_emoji} <b>WHALE TRADE</b>

<b>{self._escape_html(trade.market_name or 'Unknown Market')}</b>

{trade.side.value} {trade.outcome.value} @ {trade.price:.2f}
💰 <b>${trade.size_usd:,.0f}</b>{wr_text}

<a href="https://polygonscan.com/tx/{trade.id}">View Transaction</a>"""

        return await self._send_message(message)
    
    async def send_portfolio_update(self, portfolio: dict) -> bool:
        """Send daily portfolio summary."""
        if not self.is_configured:
            return False
        
        pnl = portfolio.get("daily_pnl", 0)
        pnl_emoji = "📈" if pnl >= 0 else "📉"
        
        message = f"""📊 <b>DAILY PORTFOLIO UPDATE</b>

💰 Value: ${portfolio.get('cash', 0) + portfolio.get('positions_value', 0):,.2f}
{pnl_emoji} Daily P&L: ${pnl:+,.2f}

<b>Performance:</b>
• Total P&L: ${portfolio.get('total_pnl', 0):+,.2f}
• Max Drawdown: {portfolio.get('max_drawdown', 0):.1%}
• Trades Today: {portfolio.get('trades_today', 0)}"""

        return await self._send_message(message)
    
    async def send_alert(self, title: str, message: str, level: str = "info") -> bool:
        """Send generic alert."""
        if not self.is_configured:
            return False
        
        emoji = {"info": "ℹ️", "warning": "⚠️", "error": "🚨", "success": "✅"}.get(level, "ℹ️")
        
        text = f"{emoji} <b>{self._escape_html(title)}</b>\n\n{self._escape_html(message)}"
        return await self._send_message(text)
    
    async def _send_message(
        self, 
        text: str, 
        reply_markup: Optional[dict] = None
    ) -> bool:
        """Send message via Telegram API."""
        client = await self._get_client()
        
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        
        if reply_markup:
            import json
            payload["reply_markup"] = json.dumps(reply_markup)
        
        try:
            response = await client.post(
                f"{self.api_url}/sendMessage",
                data=payload
            )
            response.raise_for_status()
            return True
        except Exception as e:
            logger.error(f"Telegram send failed: {e}")
            return False
    
    def _strength_emoji(self, strength: SignalStrength) -> str:
        return {
            SignalStrength.WEAK: "📊",
            SignalStrength.MODERATE: "📈",
            SignalStrength.STRONG: "🔥",
            SignalStrength.VERY_STRONG: "🚨",
        }.get(strength, "📊")
    
    def _escape_html(self, text: str) -> str:
        if not text:
            return ""
        return (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )


class DiscordNotifier:
    """Send notifications via Discord webhook."""
    
    def __init__(self, webhook_url: Optional[str] = None):
        self.webhook_url = webhook_url or config.discord_webhook
        self._client: Optional[httpx.AsyncClient] = None
    
    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=30.0)
        return self._client
    
    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()
    
    @property
    def is_configured(self) -> bool:
        return bool(self.webhook_url)
    
    async def send_signal(self, signal: Signal) -> bool:
        """Send signal as Discord embed."""
        if not self.is_configured:
            return False
        
        color = {
            SignalStrength.WEAK: 0x808080,
            SignalStrength.MODERATE: 0x00d26a,
            SignalStrength.STRONG: 0xffa500,
            SignalStrength.VERY_STRONG: 0xff0000,
        }.get(signal.strength, 0x00d26a)
        
        embed = {
            "title": f"🎯 {signal.strength.value.upper()} SIGNAL",
            "description": signal.market_name,
            "color": color,
            "fields": [
                {
                    "name": "Action",
                    "value": f"{signal.recommended_side.value} {signal.recommended_outcome.value}",
                    "inline": True
                },
                {
                    "name": "Price",
                    "value": f"{signal.entry_price:.2f}",
                    "inline": True
                },
                {
                    "name": "Confidence",
                    "value": f"{signal.confidence:.0%}",
                    "inline": True
                },
                {
                    "name": "Smart Traders",
                    "value": str(signal.smart_money_count),
                    "inline": True
                },
                {
                    "name": "Avg Win Rate",
                    "value": f"{signal.avg_win_rate:.1%}",
                    "inline": True
                },
                {
                    "name": "Volume",
                    "value": f"${signal.total_volume:,.0f}",
                    "inline": True
                },
                {
                    "name": "Position Size",
                    "value": f"{signal.suggested_size_pct:.1%}",
                    "inline": True
                },
            ],
            "url": f"https://polymarket.com/event/{signal.market_slug}",
            "timestamp": signal.created_at.isoformat(),
        }
        
        return await self._send_webhook({"embeds": [embed]})
    
    async def send_whale_alert(self, trade: Trade) -> bool:
        """Send whale alert as Discord embed."""
        if not self.is_configured:
            return False
        
        color = 0x00d26a if trade.side.value == "BUY" else 0xff4757
        
        embed = {
            "title": f"🐋 WHALE TRADE - ${trade.size_usd:,.0f}",
            "description": trade.market_name,
            "color": color,
            "fields": [
                {
                    "name": "Side",
                    "value": trade.side.value,
                    "inline": True
                },
                {
                    "name": "Outcome",
                    "value": trade.outcome.value,
                    "inline": True
                },
                {
                    "name": "Price",
                    "value": f"{trade.price:.2f}",
                    "inline": True
                },
            ],
            "url": f"https://polymarket.com/event/{trade.market_slug}",
            "timestamp": trade.timestamp.isoformat(),
        }
        
        return await self._send_webhook({"embeds": [embed]})
    
    async def _send_webhook(self, payload: dict) -> bool:
        """Send webhook payload."""
        client = await self._get_client()
        
        try:
            response = await client.post(self.webhook_url, json=payload)
            response.raise_for_status()
            return True
        except Exception as e:
            logger.error(f"Discord webhook failed: {e}")
            return False


class NotificationManager:
    """Unified notification manager for all channels."""
    
    def __init__(self):
        self.telegram = TelegramNotifier()
        self.discord = DiscordNotifier()
    
    async def close(self):
        await self.telegram.close()
        await self.discord.close()
    
    async def send_signal(self, signal: Signal):
        """Send signal to all configured channels."""
        tasks = []
        
        if self.telegram.is_configured:
            tasks.append(self.telegram.send_signal(signal))
        
        if self.discord.is_configured:
            tasks.append(self.discord.send_signal(signal))
        
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
    
    async def send_whale_alert(self, trade: Trade, trader_stats=None):
        """Send whale alert to all configured channels."""
        tasks = []
        
        if self.telegram.is_configured:
            tasks.append(self.telegram.send_whale_alert(trade, trader_stats))
        
        if self.discord.is_configured:
            tasks.append(self.discord.send_whale_alert(trade))
        
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
    
    async def send_alert(self, title: str, message: str, level: str = "info"):
        """Send generic alert."""
        if self.telegram.is_configured:
            await self.telegram.send_alert(title, message, level)

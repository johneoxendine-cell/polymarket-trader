"""
REST API for Polymarket Trader

Endpoints for monitoring, signals, and portfolio management.
"""
import asyncio
import logging
from datetime import datetime
from typing import Optional
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from ..main import PolymarketTrader
from ..execution.executor import ExecutionMode
from ..models.entities import SignalStrength

logger = logging.getLogger(__name__)

# Global trader instance
trader: Optional[PolymarketTrader] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown handling."""
    global trader
    
    logger.info("Starting API server...")
    
    # Create and start trader
    trader = PolymarketTrader(
        execution_mode=ExecutionMode.PAPER,
        auto_execute=False,
        min_signal_strength="moderate"
    )
    await trader.start()
    
    yield
    
    # Shutdown
    if trader:
        await trader.stop()


app = FastAPI(
    title="Polymarket Trader API",
    description="Smart money tracking and signal generation for Polymarket",
    version="1.0.0",
    lifespan=lifespan
)

# CORS for web dashboard
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ==================== MODELS ====================

class SignalResponse(BaseModel):
    id: str
    created_at: str
    market_name: str
    market_slug: str
    category: str
    side: str
    outcome: str
    entry_price: float
    strength: str
    confidence: float
    smart_money_count: int
    total_volume: float
    avg_win_rate: float
    suggested_size_pct: float
    executed: bool


class TraderStatsResponse(BaseModel):
    address: str
    is_smart_money: bool
    win_rate: Optional[float]
    roi: Optional[float]
    total_volume: float
    total_pnl: float
    markets_won: int
    markets_lost: int
    account_age_days: Optional[int]


class PortfolioResponse(BaseModel):
    cash: float
    positions_value: float
    total_value: float
    total_pnl: float
    realized_pnl: float
    unrealized_pnl: float
    daily_pnl: float
    max_drawdown: float
    trades_today: int


class ExecuteRequest(BaseModel):
    signal_id: str
    size_override: Optional[float] = None


class PositionResponse(BaseModel):
    id: int
    market_id: str
    market_name: str
    outcome: str
    shares: float
    entry_price: float
    current_price: float
    pnl: Optional[float]
    status: str


# ==================== ENDPOINTS ====================

@app.get("/")
async def root():
    """API info."""
    return {
        "name": "Polymarket Trader API",
        "version": "1.0.0",
        "status": "running" if trader and trader._running else "stopped"
    }


@app.get("/status")
async def get_status():
    """Get full system status."""
    if not trader:
        raise HTTPException(500, "Trader not initialized")
    
    return trader.get_status()


@app.get("/signals", response_model=list[SignalResponse])
async def get_signals(
    active_only: bool = Query(True, description="Only return active signals"),
    limit: int = Query(50, ge=1, le=200)
):
    """Get signals."""
    if not trader:
        raise HTTPException(500, "Trader not initialized")
    
    if active_only:
        signals = trader.db.get_active_signals()
    else:
        # Get all recent signals
        with trader.db._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM signals ORDER BY created_at DESC LIMIT ?",
                (limit,)
            ).fetchall()
            signals = [trader.db._row_to_signal(r) for r in rows]
    
    return [
        SignalResponse(
            id=s.id,
            created_at=s.created_at.isoformat(),
            market_name=s.market_name,
            market_slug=s.market_slug,
            category=s.category,
            side=s.recommended_side.value,
            outcome=s.recommended_outcome.value,
            entry_price=s.entry_price,
            strength=s.strength.value,
            confidence=s.confidence,
            smart_money_count=s.smart_money_count,
            total_volume=s.total_volume,
            avg_win_rate=s.avg_win_rate,
            suggested_size_pct=s.suggested_size_pct,
            executed=s.executed,
        )
        for s in signals[:limit]
    ]


@app.get("/signals/{signal_id}")
async def get_signal(signal_id: str):
    """Get a specific signal."""
    if not trader:
        raise HTTPException(500, "Trader not initialized")
    
    signal = trader.db.get_signal(signal_id)
    if not signal:
        raise HTTPException(404, "Signal not found")
    
    return SignalResponse(
        id=signal.id,
        created_at=signal.created_at.isoformat(),
        market_name=signal.market_name,
        market_slug=signal.market_slug,
        category=signal.category,
        side=signal.recommended_side.value,
        outcome=signal.recommended_outcome.value,
        entry_price=signal.entry_price,
        strength=signal.strength.value,
        confidence=signal.confidence,
        smart_money_count=signal.smart_money_count,
        total_volume=signal.total_volume,
        avg_win_rate=signal.avg_win_rate,
        suggested_size_pct=signal.suggested_size_pct,
        executed=signal.executed,
    )


@app.post("/signals/{signal_id}/execute")
async def execute_signal(signal_id: str, request: ExecuteRequest):
    """Execute a signal."""
    if not trader:
        raise HTTPException(500, "Trader not initialized")
    
    signal = trader.db.get_signal(signal_id)
    if not signal:
        raise HTTPException(404, "Signal not found")
    
    if signal.executed:
        raise HTTPException(400, "Signal already executed")
    
    result = await trader.executor.execute_signal(signal, request.size_override)
    
    return {
        "success": result.success,
        "summary": result.summary,
        "error": result.error,
        "entry_price": result.entry_price,
        "size_usd": result.size_usd,
    }


@app.get("/traders", response_model=list[TraderStatsResponse])
async def get_smart_traders(limit: int = Query(50, ge=1, le=200)):
    """Get tracked smart money traders."""
    if not trader:
        raise HTTPException(500, "Trader not initialized")
    
    traders = trader.db.get_smart_money_traders()
    
    return [
        TraderStatsResponse(
            address=t.address,
            is_smart_money=t.is_smart_money,
            win_rate=t.win_rate,
            roi=t.roi,
            total_volume=t.total_volume,
            total_pnl=t.total_pnl,
            markets_won=t.markets_won,
            markets_lost=t.markets_lost,
            account_age_days=t.account_age_days,
        )
        for t in traders[:limit]
    ]


@app.get("/traders/{wallet}", response_model=TraderStatsResponse)
async def analyze_trader(wallet: str, refresh: bool = Query(False)):
    """Analyze a specific trader."""
    if not trader:
        raise HTTPException(500, "Trader not initialized")
    
    if refresh:
        result = await trader.monitor.analyze_trader(wallet)
        stats = trader.db.get_trader_stats(wallet)
    else:
        stats = trader.db.get_trader_stats(wallet)
        if not stats:
            result = await trader.monitor.analyze_trader(wallet)
            stats = trader.db.get_trader_stats(wallet)
    
    if not stats:
        raise HTTPException(404, "Trader not found")
    
    return TraderStatsResponse(
        address=stats.address,
        is_smart_money=stats.is_smart_money,
        win_rate=stats.win_rate,
        roi=stats.roi,
        total_volume=stats.total_volume,
        total_pnl=stats.total_pnl,
        markets_won=stats.markets_won,
        markets_lost=stats.markets_lost,
        account_age_days=stats.account_age_days,
    )


@app.get("/portfolio", response_model=PortfolioResponse)
async def get_portfolio():
    """Get portfolio summary."""
    if not trader:
        raise HTTPException(500, "Trader not initialized")
    
    portfolio = trader.executor.get_portfolio_summary()
    
    return PortfolioResponse(
        cash=portfolio.get("cash", 0),
        positions_value=portfolio.get("positions_value", 0),
        total_value=portfolio.get("total_value", 0),
        total_pnl=portfolio.get("total_pnl", 0),
        realized_pnl=portfolio.get("realized_pnl", 0),
        unrealized_pnl=portfolio.get("unrealized_pnl", 0),
        daily_pnl=portfolio.get("daily_pnl", 0),
        max_drawdown=portfolio.get("max_drawdown", 0),
        trades_today=portfolio.get("trades_today", 0),
    )


@app.get("/positions", response_model=list[PositionResponse])
async def get_positions(status: str = Query("open", regex="^(open|closed|all)$")):
    """Get portfolio positions."""
    if not trader:
        raise HTTPException(500, "Trader not initialized")
    
    with trader.db._conn() as conn:
        if status == "all":
            rows = conn.execute(
                "SELECT * FROM portfolio_positions ORDER BY entry_time DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM portfolio_positions WHERE status = ? ORDER BY entry_time DESC",
                (status,)
            ).fetchall()
    
    return [
        PositionResponse(
            id=r["id"],
            market_id=r["market_id"],
            market_name=r["market_name"] or "",
            outcome=r["outcome"],
            shares=r["shares"],
            entry_price=r["entry_price"],
            current_price=r["current_price"] or r["entry_price"],
            pnl=r["pnl"],
            status=r["status"],
        )
        for r in rows
    ]


@app.post("/positions/{position_id}/close")
async def close_position(position_id: int):
    """Close a position."""
    if not trader:
        raise HTTPException(500, "Trader not initialized")
    
    result = await trader.executor.close_position(position_id)
    
    if not result.success:
        raise HTTPException(400, result.error)
    
    return {
        "success": True,
        "summary": result.summary,
        "pnl": result.size_usd - (result.entry_price * result.size_usd / result.entry_price) if result.entry_price else 0
    }


@app.get("/trades")
async def get_trades(
    limit: int = Query(100, ge=1, le=500),
    min_size: float = Query(0, ge=0)
):
    """Get recent trades."""
    if not trader:
        raise HTTPException(500, "Trader not initialized")
    
    trades = trader.db.get_recent_trades(limit=limit, min_size=min_size)
    
    return [
        {
            "id": t.id,
            "timestamp": t.timestamp.isoformat(),
            "trader_address": t.trader_address,
            "market_name": t.market_name,
            "side": t.side.value,
            "outcome": t.outcome.value,
            "size_usd": t.size_usd,
            "price": t.price,
            "category": t.category,
        }
        for t in trades
    ]


@app.post("/refresh-traders")
async def refresh_traders(background_tasks: BackgroundTasks):
    """Trigger smart trader refresh."""
    if not trader:
        raise HTTPException(500, "Trader not initialized")
    
    background_tasks.add_task(trader.monitor.manual_refresh_traders)
    
    return {"status": "refresh started"}


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "timestamp": datetime.utcnow().isoformat(),
        "trader_running": trader._running if trader else False,
    }


def run_server(host: str = "0.0.0.0", port: int = 8000):
    """Run the API server."""
    import uvicorn
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    run_server()

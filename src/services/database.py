"""
SQLite database for persistent storage.
"""
import sqlite3
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional
from contextlib import contextmanager

from ..config import config
from ..models.entities import (
    Trade, TraderStats, Signal, Market, Position,
    Side, Outcome, SignalStrength, MarketStatus
)

logger = logging.getLogger(__name__)


class Database:
    """SQLite database for trades, traders, signals, and portfolio."""
    
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or config.db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
    
    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()
    
    def _init_db(self):
        """Create tables if they don't exist."""
        with self._conn() as conn:
            conn.executescript("""
                -- Trades table
                CREATE TABLE IF NOT EXISTS trades (
                    id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    trader_address TEXT NOT NULL,
                    market_id TEXT NOT NULL,
                    condition_id TEXT,
                    side TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    size_usd REAL NOT NULL,
                    price REAL NOT NULL,
                    market_name TEXT,
                    market_slug TEXT,
                    category TEXT,
                    processed_at TEXT DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_trades_timestamp ON trades(timestamp DESC);
                CREATE INDEX IF NOT EXISTS idx_trades_trader ON trades(trader_address);
                CREATE INDEX IF NOT EXISTS idx_trades_market ON trades(market_id);
                CREATE INDEX IF NOT EXISTS idx_trades_size ON trades(size_usd DESC);
                
                -- Trader stats cache
                CREATE TABLE IF NOT EXISTS trader_stats (
                    address TEXT PRIMARY KEY,
                    total_trades INTEGER DEFAULT 0,
                    total_volume REAL DEFAULT 0,
                    total_pnl REAL DEFAULT 0,
                    markets_traded INTEGER DEFAULT 0,
                    markets_won INTEGER DEFAULT 0,
                    markets_lost INTEGER DEFAULT 0,
                    win_rate REAL,
                    roi REAL,
                    avg_trade_size REAL,
                    category_stats TEXT,  -- JSON
                    first_trade TEXT,
                    last_trade TEXT,
                    last_updated TEXT,
                    is_smart_money INTEGER DEFAULT 0
                );
                
                -- Signals table
                CREATE TABLE IF NOT EXISTS signals (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    market_id TEXT NOT NULL,
                    market_name TEXT,
                    market_slug TEXT,
                    category TEXT,
                    recommended_side TEXT NOT NULL,
                    recommended_outcome TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    strength TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    trigger_trades TEXT,  -- JSON array of trade IDs
                    smart_money_count INTEGER DEFAULT 0,
                    total_volume REAL DEFAULT 0,
                    avg_win_rate REAL DEFAULT 0,
                    suggested_size_pct REAL DEFAULT 0,
                    kelly_size REAL DEFAULT 0,
                    price_at_signal REAL,
                    current_price REAL,
                    executed INTEGER DEFAULT 0,
                    execution_price REAL,
                    pnl REAL,
                    closed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_signals_created ON signals(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_signals_market ON signals(market_id);
                CREATE INDEX IF NOT EXISTS idx_signals_strength ON signals(strength);
                
                -- Markets cache
                CREATE TABLE IF NOT EXISTS markets (
                    id TEXT PRIMARY KEY,
                    condition_id TEXT,
                    question TEXT,
                    slug TEXT,
                    category TEXT,
                    end_date TEXT,
                    yes_price REAL,
                    no_price REAL,
                    volume REAL,
                    liquidity REAL,
                    status TEXT,
                    resolved_outcome TEXT,
                    resolution_time TEXT,
                    last_updated TEXT DEFAULT CURRENT_TIMESTAMP
                );
                
                -- Portfolio state
                CREATE TABLE IF NOT EXISTS portfolio (
                    id INTEGER PRIMARY KEY CHECK (id = 1),  -- Singleton
                    bankroll REAL DEFAULT 10000,
                    cash REAL DEFAULT 10000,
                    positions_value REAL DEFAULT 0,
                    total_pnl REAL DEFAULT 0,
                    realized_pnl REAL DEFAULT 0,
                    unrealized_pnl REAL DEFAULT 0,
                    daily_pnl REAL DEFAULT 0,
                    max_drawdown REAL DEFAULT 0,
                    trades_today INTEGER DEFAULT 0,
                    peak_value REAL DEFAULT 10000,
                    last_updated TEXT DEFAULT CURRENT_TIMESTAMP
                );
                INSERT OR IGNORE INTO portfolio (id) VALUES (1);
                
                -- Portfolio positions
                CREATE TABLE IF NOT EXISTS portfolio_positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    market_id TEXT NOT NULL,
                    market_name TEXT,
                    outcome TEXT NOT NULL,
                    shares REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    current_price REAL,
                    entry_time TEXT NOT NULL,
                    signal_id TEXT,
                    status TEXT DEFAULT 'open',  -- open, closed
                    exit_price REAL,
                    exit_time TEXT,
                    pnl REAL,
                    UNIQUE(market_id, outcome, status)
                );
                
                -- Trade history for backtesting
                CREATE TABLE IF NOT EXISTS backtest_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_date TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    start_date TEXT,
                    end_date TEXT,
                    total_signals INTEGER,
                    signals_taken INTEGER,
                    winning_trades INTEGER,
                    losing_trades INTEGER,
                    total_pnl REAL,
                    roi REAL,
                    max_drawdown REAL,
                    sharpe_ratio REAL,
                    parameters TEXT  -- JSON
                );
                
                -- Price snapshots for tracking signal performance
                CREATE TABLE IF NOT EXISTS price_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    price REAL NOT NULL,
                    FOREIGN KEY (signal_id) REFERENCES signals(id)
                );
                CREATE INDEX IF NOT EXISTS idx_snapshots_signal ON price_snapshots(signal_id);
            """)
            logger.info(f"Database initialized at {self.db_path}")
    
    # ==================== TRADES ====================
    
    def save_trade(self, trade: Trade) -> bool:
        """Save a trade, return True if new."""
        with self._conn() as conn:
            try:
                conn.execute("""
                    INSERT OR IGNORE INTO trades 
                    (id, timestamp, trader_address, market_id, condition_id, 
                     side, outcome, size_usd, price, market_name, market_slug, category)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    trade.id,
                    trade.timestamp.isoformat(),
                    trade.trader_address,
                    trade.market_id,
                    trade.condition_id,
                    trade.side.value,
                    trade.outcome.value,
                    trade.size_usd,
                    trade.price,
                    trade.market_name,
                    trade.market_slug,
                    trade.category,
                ))
                return conn.total_changes > 0
            except sqlite3.Error as e:
                logger.error(f"Error saving trade: {e}")
                return False
    
    def get_trade(self, trade_id: str) -> Optional[Trade]:
        """Get a trade by ID."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM trades WHERE id = ?", (trade_id,)
            ).fetchone()
            return self._row_to_trade(row) if row else None
    
    def get_recent_trades(self, limit: int = 100, min_size: float = 0) -> list[Trade]:
        """Get recent trades."""
        with self._conn() as conn:
            rows = conn.execute("""
                SELECT * FROM trades 
                WHERE size_usd >= ?
                ORDER BY timestamp DESC 
                LIMIT ?
            """, (min_size, limit)).fetchall()
            return [self._row_to_trade(r) for r in rows]
    
    def trade_exists(self, trade_id: str) -> bool:
        """Check if trade already processed."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM trades WHERE id = ?", (trade_id,)
            ).fetchone()
            return row is not None
    
    def _row_to_trade(self, row) -> Trade:
        return Trade(
            id=row["id"],
            timestamp=datetime.fromisoformat(row["timestamp"]),
            trader_address=row["trader_address"],
            market_id=row["market_id"],
            condition_id=row["condition_id"],
            side=Side(row["side"]),
            outcome=Outcome(row["outcome"]),
            size_usd=row["size_usd"],
            price=row["price"],
            market_name=row["market_name"],
            market_slug=row["market_slug"],
            category=row["category"],
        )
    
    # ==================== TRADER STATS ====================
    
    def save_trader_stats(self, stats: TraderStats):
        """Save or update trader stats."""
        with self._conn() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO trader_stats
                (address, total_trades, total_volume, total_pnl, markets_traded,
                 markets_won, markets_lost, win_rate, roi, avg_trade_size,
                 category_stats, first_trade, last_trade, last_updated, is_smart_money)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                stats.address,
                stats.total_trades,
                stats.total_volume,
                stats.total_pnl,
                stats.markets_traded,
                stats.markets_won,
                stats.markets_lost,
                stats.win_rate,
                stats.roi,
                stats.avg_trade_size,
                json.dumps(stats.category_stats),
                stats.first_trade.isoformat() if stats.first_trade else None,
                stats.last_trade.isoformat() if stats.last_trade else None,
                datetime.utcnow().isoformat(),
                1 if stats.is_smart_money else 0,
            ))
    
    def get_trader_stats(self, address: str) -> Optional[TraderStats]:
        """Get cached trader stats."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM trader_stats WHERE address = ?", (address.lower(),)
            ).fetchone()
            return self._row_to_stats(row) if row else None
    
    def get_smart_money_traders(self) -> list[TraderStats]:
        """Get all traders flagged as smart money."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM trader_stats WHERE is_smart_money = 1 ORDER BY roi DESC"
            ).fetchall()
            return [self._row_to_stats(r) for r in rows]
    
    def _row_to_stats(self, row) -> TraderStats:
        return TraderStats(
            address=row["address"],
            total_trades=row["total_trades"],
            total_volume=row["total_volume"],
            total_pnl=row["total_pnl"],
            markets_traded=row["markets_traded"],
            markets_won=row["markets_won"],
            markets_lost=row["markets_lost"],
            win_rate=row["win_rate"],
            roi=row["roi"],
            avg_trade_size=row["avg_trade_size"],
            category_stats=json.loads(row["category_stats"]) if row["category_stats"] else {},
            first_trade=datetime.fromisoformat(row["first_trade"]) if row["first_trade"] else None,
            last_trade=datetime.fromisoformat(row["last_trade"]) if row["last_trade"] else None,
            last_updated=datetime.fromisoformat(row["last_updated"]) if row["last_updated"] else None,
        )
    
    # ==================== SIGNALS ====================
    
    def save_signal(self, signal: Signal):
        """Save a new signal."""
        with self._conn() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO signals
                (id, created_at, expires_at, market_id, market_name, market_slug,
                 category, recommended_side, recommended_outcome, entry_price,
                 strength, confidence, trigger_trades, smart_money_count,
                 total_volume, avg_win_rate, suggested_size_pct, kelly_size,
                 price_at_signal, executed)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                signal.id,
                signal.created_at.isoformat(),
                signal.expires_at.isoformat(),
                signal.market_id,
                signal.market_name,
                signal.market_slug,
                signal.category,
                signal.recommended_side.value,
                signal.recommended_outcome.value,
                signal.entry_price,
                signal.strength.value,
                signal.confidence,
                json.dumps(signal.trigger_trades),
                signal.smart_money_count,
                signal.total_volume,
                signal.avg_win_rate,
                signal.suggested_size_pct,
                signal.kelly_size,
                signal.price_at_signal,
                0,
            ))
    
    def get_active_signals(self) -> list[Signal]:
        """Get non-expired, non-executed signals."""
        now = datetime.utcnow().isoformat()
        with self._conn() as conn:
            rows = conn.execute("""
                SELECT * FROM signals 
                WHERE expires_at > ? AND executed = 0
                ORDER BY confidence DESC
            """, (now,)).fetchall()
            return [self._row_to_signal(r) for r in rows]
    
    def get_signal(self, signal_id: str) -> Optional[Signal]:
        """Get signal by ID."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM signals WHERE id = ?", (signal_id,)
            ).fetchone()
            return self._row_to_signal(row) if row else None
    
    def mark_signal_executed(self, signal_id: str, execution_price: float):
        """Mark signal as executed."""
        with self._conn() as conn:
            conn.execute("""
                UPDATE signals SET executed = 1, execution_price = ?
                WHERE id = ?
            """, (execution_price, signal_id))
    
    def get_recent_market_signals(self, market_id: str, minutes: int = 30) -> list[Signal]:
        """Check for recent signals on same market (cooldown)."""
        cutoff = datetime.utcnow().isoformat()
        with self._conn() as conn:
            rows = conn.execute("""
                SELECT * FROM signals 
                WHERE market_id = ? 
                AND created_at > datetime(?, '-' || ? || ' minutes')
            """, (market_id, cutoff, minutes)).fetchall()
            return [self._row_to_signal(r) for r in rows]
    
    def _row_to_signal(self, row) -> Signal:
        return Signal(
            id=row["id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            expires_at=datetime.fromisoformat(row["expires_at"]),
            market_id=row["market_id"],
            market_name=row["market_name"],
            market_slug=row["market_slug"],
            category=row["category"],
            recommended_side=Side(row["recommended_side"]),
            recommended_outcome=Outcome(row["recommended_outcome"]),
            entry_price=row["entry_price"],
            strength=SignalStrength(row["strength"]),
            confidence=row["confidence"],
            trigger_trades=json.loads(row["trigger_trades"]) if row["trigger_trades"] else [],
            smart_money_count=row["smart_money_count"],
            total_volume=row["total_volume"],
            avg_win_rate=row["avg_win_rate"],
            suggested_size_pct=row["suggested_size_pct"],
            kelly_size=row["kelly_size"],
            price_at_signal=row["price_at_signal"],
            executed=bool(row["executed"]),
            execution_price=row["execution_price"],
        )
    
    # ==================== PORTFOLIO ====================
    
    def get_portfolio(self) -> dict:
        """Get current portfolio state."""
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
            return dict(row) if row else {}
    
    def update_portfolio(self, **kwargs):
        """Update portfolio fields."""
        if not kwargs:
            return
        
        fields = ", ".join(f"{k} = ?" for k in kwargs.keys())
        values = list(kwargs.values())
        
        with self._conn() as conn:
            conn.execute(f"""
                UPDATE portfolio SET {fields}, last_updated = ?
                WHERE id = 1
            """, values + [datetime.utcnow().isoformat()])
    
    # ==================== BACKTEST ====================
    
    def save_backtest_result(
        self,
        strategy: str,
        start_date: str,
        end_date: str,
        total_signals: int,
        signals_taken: int,
        winning_trades: int,
        losing_trades: int,
        total_pnl: float,
        roi: float,
        max_drawdown: float,
        sharpe_ratio: float,
        parameters: dict
    ):
        """Save backtest results."""
        with self._conn() as conn:
            conn.execute("""
                INSERT INTO backtest_results
                (run_date, strategy, start_date, end_date, total_signals,
                 signals_taken, winning_trades, losing_trades, total_pnl,
                 roi, max_drawdown, sharpe_ratio, parameters)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                datetime.utcnow().isoformat(),
                strategy,
                start_date,
                end_date,
                total_signals,
                signals_taken,
                winning_trades,
                losing_trades,
                total_pnl,
                roi,
                max_drawdown,
                sharpe_ratio,
                json.dumps(parameters),
            ))

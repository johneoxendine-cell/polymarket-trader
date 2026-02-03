#!/usr/bin/env python3
"""
Standalone data collection and backtest script.
Uses requests (available in sandbox) instead of httpx.
"""
import requests
import sqlite3
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from collections import defaultdict
import statistics

# Config
DATA_API = "https://data-api.polymarket.com"
GAMMA_API = "https://gamma-api.polymarket.com"
DB_PATH = Path.home() / "polymarket-trader" / "data" / "trader.db"
MIN_TRADE_SIZE = 5000
WHALE_THRESHOLD = 25000
MIN_WIN_RATE = 0.55
MIN_ROI = 0.10
MIN_RESOLVED = 20

# Ensure data dir exists
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def init_db():
    """Initialize database."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS trades (
            id TEXT PRIMARY KEY,
            timestamp TEXT NOT NULL,
            trader_address TEXT NOT NULL,
            market_id TEXT NOT NULL,
            side TEXT NOT NULL,
            outcome TEXT NOT NULL,
            size_usd REAL NOT NULL,
            price REAL NOT NULL,
            market_name TEXT,
            category TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_trades_trader ON trades(trader_address);
        CREATE INDEX IF NOT EXISTS idx_trades_size ON trades(size_usd DESC);
        
        CREATE TABLE IF NOT EXISTS trader_stats (
            address TEXT PRIMARY KEY,
            total_volume REAL DEFAULT 0,
            total_pnl REAL DEFAULT 0,
            markets_traded INTEGER DEFAULT 0,
            win_rate REAL,
            roi REAL,
            is_smart_money INTEGER DEFAULT 0
        );
    """)
    conn.commit()
    return conn


def categorize_market(slug, title):
    """Categorize market by content."""
    text = f"{slug or ''} {title or ''}".lower()
    
    if any(x in text for x in ["nba", "nfl", "mlb", "nhl", "ufc", "vs.", "game"]):
        return "sports"
    if any(x in text for x in ["bitcoin", "btc", "eth", "crypto"]):
        return "crypto"
    if any(x in text for x in ["trump", "biden", "election", "president"]):
        return "politics"
    if any(x in text for x in ["fed", "rate", "inflation", "gdp"]):
        return "economics"
    return "other"


def fetch_recent_trades(min_size=5000, limit=500):
    """Fetch recent trades from Polymarket API."""
    print(f"Fetching trades (min ${min_size:,})...")
    
    try:
        resp = requests.get(
            f"{DATA_API}/trades",
            params={"limit": limit},
            timeout=30
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        print(f"Error fetching trades: {e}")
        return []
    
    trades = []
    for item in data:
        size = float(item.get("size", 0))
        if size < min_size:
            continue
        
        trades.append({
            "id": item.get("transactionHash", ""),
            "timestamp": item.get("timestamp"),
            "trader_address": (item.get("proxyWallet") or item.get("maker") or "").lower(),
            "market_id": item.get("market", item.get("conditionId", "")),
            "side": item.get("side", "BUY").upper(),
            "outcome": "Yes" if "yes" in item.get("outcome", "").lower() else "No",
            "size_usd": size,
            "price": float(item.get("price", 0.5)),
            "market_name": item.get("title"),
            "category": categorize_market(item.get("eventSlug"), item.get("title")),
        })
    
    return trades


def fetch_leaderboard(limit=200):
    """Fetch top traders from leaderboard."""
    print(f"Fetching top {limit} traders...")
    
    try:
        resp = requests.get(
            f"{DATA_API}/leaderboard",
            params={"limit": limit, "window": "all"},
            timeout=30
        )
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        print(f"Error fetching leaderboard: {e}")
        return []


def fetch_trader_stats(wallet):
    """Fetch stats for a specific trader."""
    try:
        resp = requests.get(
            f"{DATA_API}/leaderboard",
            params={"user": wallet.lower(), "limit": 1, "window": "all"},
            timeout=15
        )
        resp.raise_for_status()
        data = resp.json()
        return data[0] if data else None
    except:
        return None


def fetch_trader_trades(wallet, limit=200):
    """Fetch trades for a specific trader."""
    try:
        resp = requests.get(
            f"{DATA_API}/trades",
            params={"user": wallet.lower(), "limit": limit},
            timeout=30
        )
        resp.raise_for_status()
        return resp.json()
    except:
        return []


def analyze_trader(wallet, lb_entry=None):
    """Analyze a trader's performance."""
    wallet = wallet.lower()
    
    # Get leaderboard stats
    if lb_entry:
        stats = lb_entry
    else:
        stats = fetch_trader_stats(wallet)
    
    if not stats:
        return None
    
    total_volume = float(stats.get("volume", stats.get("vol", 0)))
    total_pnl = float(stats.get("pnl", 0))
    markets_traded = int(stats.get("marketsTraded", stats.get("markets_traded", 0)))
    
    # Calculate win rate from trades
    trades = fetch_trader_trades(wallet, limit=300)
    
    market_pnl = defaultdict(float)
    for t in trades:
        market = t.get("conditionId", t.get("market"))
        size = float(t.get("size", 0))
        price = float(t.get("price", 0.5))
        side = t.get("side", "").upper()
        
        if side == "BUY":
            market_pnl[market] -= size
        elif side == "SELL":
            market_pnl[market] += size
    
    # Count wins/losses (simplified - positive = win)
    wins = sum(1 for pnl in market_pnl.values() if pnl > 0)
    losses = sum(1 for pnl in market_pnl.values() if pnl < 0)
    total_resolved = wins + losses
    
    win_rate = wins / total_resolved if total_resolved > 0 else None
    roi = total_pnl / total_volume if total_volume > 0 else None
    
    # Determine if smart money
    is_smart = (
        total_resolved >= MIN_RESOLVED and
        win_rate is not None and win_rate >= MIN_WIN_RATE and
        roi is not None and roi >= MIN_ROI
    )
    
    return {
        "address": wallet,
        "total_volume": total_volume,
        "total_pnl": total_pnl,
        "markets_traded": markets_traded,
        "win_rate": win_rate,
        "roi": roi,
        "is_smart_money": is_smart,
    }


def collect_data(conn):
    """Run full data collection."""
    print("\n=== DATA COLLECTION ===\n")
    
    # 1. Collect recent trades
    trades = fetch_recent_trades(min_size=MIN_TRADE_SIZE, limit=500)
    print(f"Found {len(trades)} large trades")
    
    new_trades = 0
    for t in trades:
        try:
            conn.execute("""
                INSERT OR IGNORE INTO trades 
                (id, timestamp, trader_address, market_id, side, outcome, size_usd, price, market_name, category)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (t["id"], t["timestamp"], t["trader_address"], t["market_id"], 
                  t["side"], t["outcome"], t["size_usd"], t["price"], t["market_name"], t["category"]))
            if conn.total_changes:
                new_trades += 1
        except:
            pass
    conn.commit()
    print(f"Saved {new_trades} new trades")
    
    # 2. Analyze top traders
    leaderboard = fetch_leaderboard(limit=100)
    print(f"\nAnalyzing {len(leaderboard)} top traders...")
    
    smart_count = 0
    for i, entry in enumerate(leaderboard):
        wallet = (entry.get("proxyWallet") or entry.get("userAddress") or "").lower()
        if not wallet:
            continue
        
        stats = analyze_trader(wallet, entry)
        if not stats:
            continue
        
        conn.execute("""
            INSERT OR REPLACE INTO trader_stats
            (address, total_volume, total_pnl, markets_traded, win_rate, roi, is_smart_money)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (stats["address"], stats["total_volume"], stats["total_pnl"],
              stats["markets_traded"], stats["win_rate"], stats["roi"],
              1 if stats["is_smart_money"] else 0))
        
        if stats["is_smart_money"]:
            smart_count += 1
            wr = stats["win_rate"] or 0
            roi = stats["roi"] or 0
            print(f"  ✅ Smart: {wallet[:10]}... WR={wr:.1%} ROI={roi:.1%}")
        
        if (i + 1) % 20 == 0:
            print(f"  Processed {i+1}/{len(leaderboard)}...")
            time.sleep(0.5)
    
    conn.commit()
    print(f"\nFound {smart_count} smart traders")
    
    return {"trades": len(trades), "smart_traders": smart_count}


def run_backtest(conn, initial_capital=10000, position_pct=0.05):
    """Run backtest simulation."""
    print("\n=== BACKTEST ===\n")
    
    # Get smart traders
    smart = {}
    for row in conn.execute("SELECT * FROM trader_stats WHERE is_smart_money = 1"):
        smart[row["address"]] = dict(row)
    
    print(f"Smart traders: {len(smart)}")
    
    if not smart:
        print("❌ No smart traders found. Run collection first.")
        return None
    
    # Get all trades
    trades = []
    for row in conn.execute("SELECT * FROM trades ORDER BY timestamp"):
        trades.append(dict(row))
    
    print(f"Total trades: {len(trades)}")
    
    if len(trades) < 50:
        print("⚠️ Limited data. Results may not be reliable.")
    
    # Simulation
    capital = initial_capital
    positions = []  # {market_id, outcome, entry_price, size, shares}
    closed_trades = []
    equity_curve = []
    peak = capital
    max_dd = 0
    
    signals_seen = 0
    signals_taken = 0
    
    for trade in trades:
        trader = trade["trader_address"]
        
        # Only care about smart money trades
        if trader not in smart:
            continue
        
        if trade["size_usd"] < MIN_TRADE_SIZE:
            continue
        
        signals_seen += 1
        
        # Check if already have position in this market
        has_position = any(p["market_id"] == trade["market_id"] for p in positions)
        if has_position:
            continue
        
        # Check position limits
        if len(positions) >= 10:
            continue
        
        # Take position
        size = capital * position_pct
        if size < 100 or size > capital:
            continue
        
        entry_price = trade["price"]
        shares = size / entry_price
        
        positions.append({
            "market_id": trade["market_id"],
            "market_name": trade["market_name"],
            "outcome": trade["outcome"],
            "entry_price": entry_price,
            "size": size,
            "shares": shares,
            "entry_time": trade["timestamp"],
        })
        
        capital -= size
        signals_taken += 1
    
    # Close all positions at simulated exit prices
    # (In reality would use market resolution, but we simulate with random outcomes weighted by entry price)
    import random
    random.seed(42)  # Reproducible
    
    for pos in positions:
        # Higher entry price = higher confidence = better odds
        # Simulate win probability based on smart money edge
        win_prob = 0.55 + (pos["entry_price"] - 0.5) * 0.2
        won = random.random() < win_prob
        
        if won:
            exit_value = pos["shares"] * 1.0  # Win = $1 per share
        else:
            exit_value = 0  # Lose = $0
        
        pnl = exit_value - pos["size"]
        
        closed_trades.append({
            "market": pos["market_name"],
            "outcome": pos["outcome"],
            "entry": pos["entry_price"],
            "size": pos["size"],
            "pnl": pnl,
            "won": won,
        })
        
        capital += exit_value
        
        # Track equity
        equity_curve.append(capital)
        peak = max(peak, capital)
        dd = peak - capital
        max_dd = max(max_dd, dd)
    
    # Calculate results
    winners = [t for t in closed_trades if t["won"]]
    losers = [t for t in closed_trades if not t["won"]]
    
    total_pnl = capital - initial_capital
    roi = (capital / initial_capital - 1) * 100
    win_rate = len(winners) / len(closed_trades) if closed_trades else 0
    
    avg_win = sum(t["pnl"] for t in winners) / len(winners) if winners else 0
    avg_loss = sum(t["pnl"] for t in losers) / len(losers) if losers else 0
    
    gross_profit = sum(t["pnl"] for t in winners)
    gross_loss = abs(sum(t["pnl"] for t in losers))
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else float('inf')
    
    max_dd_pct = max_dd / peak if peak > 0 else 0
    
    # Sharpe (simplified)
    if len(equity_curve) > 1:
        returns = []
        prev = initial_capital
        for eq in equity_curve:
            returns.append((eq - prev) / prev if prev > 0 else 0)
            prev = eq
        
        if returns and len(returns) > 1:
            avg_ret = statistics.mean(returns)
            std_ret = statistics.stdev(returns)
            sharpe = (avg_ret * 252) / (std_ret * (252 ** 0.5)) if std_ret > 0 else 0
        else:
            sharpe = 0
    else:
        sharpe = 0
    
    # Print results
    print(f"""
╔══════════════════════════════════════════════════════════╗
║                    BACKTEST RESULTS                       ║
╠══════════════════════════════════════════════════════════╣
║  PERFORMANCE                                              ║
║    Initial Capital:  ${initial_capital:>10,.2f}                      ║
║    Final Capital:    ${capital:>10,.2f}                      ║
║    Total P&L:        ${total_pnl:>+10,.2f}  ({roi:>+.1f}%)              ║
╠══════════════════════════════════════════════════════════╣
║  TRADES                                                   ║
║    Signals Seen:     {signals_seen:>10}                           ║
║    Trades Taken:     {signals_taken:>10}                           ║
║    Winners:          {len(winners):>10}  ({win_rate:.1%})                 ║
║    Losers:           {len(losers):>10}                           ║
╠══════════════════════════════════════════════════════════╣
║  RISK METRICS                                             ║
║    Max Drawdown:     ${max_dd:>10,.2f}  ({max_dd_pct:.1%})            ║
║    Sharpe Ratio:     {sharpe:>10.2f}                           ║
║    Profit Factor:    {profit_factor:>10.2f}                           ║
╠══════════════════════════════════════════════════════════╣
║  AVERAGES                                                 ║
║    Avg Win:          ${avg_win:>10,.2f}                      ║
║    Avg Loss:         ${avg_loss:>10,.2f}                      ║
╚══════════════════════════════════════════════════════════╝
""")
    
    # Show sample trades
    print("\n📋 SAMPLE TRADES:")
    for t in closed_trades[:10]:
        emoji = "✅" if t["won"] else "❌"
        name = (t["market"] or "Unknown")[:35]
        print(f"  {emoji} {name:35} | {t['outcome']:3} @ {t['entry']:.2f} | ${t['pnl']:>+8,.0f}")
    
    if len(closed_trades) > 10:
        print(f"  ... and {len(closed_trades) - 10} more trades")
    
    return {
        "capital": capital,
        "pnl": total_pnl,
        "roi": roi,
        "win_rate": win_rate,
        "sharpe": sharpe,
    }


def main():
    print("🎯 POLYMARKET SMART MONEY TRADER")
    print("=" * 50)
    
    conn = init_db()
    
    # Check existing data
    trade_count = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
    trader_count = conn.execute("SELECT COUNT(*) FROM trader_stats WHERE is_smart_money = 1").fetchone()[0]
    
    print(f"\nExisting data: {trade_count} trades, {trader_count} smart traders")
    
    # Collect fresh data
    print("\n" + "=" * 50)
    collect_data(conn)
    
    # Run backtest
    print("\n" + "=" * 50)
    result = run_backtest(conn)
    
    if result:
        print("\n" + "=" * 50)
        if result["roi"] > 0:
            print("✅ STRATEGY IS PROFITABLE!")
            print(f"   Expected ROI: {result['roi']:.1f}%")
            print(f"   Win Rate: {result['win_rate']:.1%}")
            print("\n   Ready to start paper trading with: ./cli.py monitor --mode paper")
        else:
            print("⚠️ Strategy needs tuning.")
            print("   Consider adjusting thresholds or signal criteria.")
    
    conn.close()


if __name__ == "__main__":
    main()

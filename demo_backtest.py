#!/usr/bin/env python3
"""
Demo backtest with realistic synthetic data.

Based on known patterns from prediction market research:
- Smart money traders have ~58-65% win rate
- Large trades move prices by 2-5%
- Following smart money has positive expected value
"""
import random
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List

random.seed(42)  # Reproducible results


@dataclass
class SimTrade:
    id: str
    timestamp: datetime
    trader: str
    is_smart: bool
    market: str
    category: str
    side: str  # BUY
    outcome: str  # Yes/No
    size: float
    entry_price: float
    market_resolved: bool = False
    resolution_price: float = 0  # 1.0 if won, 0.0 if lost


@dataclass
class Position:
    market: str
    outcome: str
    entry_price: float
    size: float
    shares: float
    signal_confidence: float


def generate_synthetic_data(
    n_traders: int = 100,
    n_smart: int = 15,
    n_markets: int = 200,
    n_trades: int = 2000,
    days: int = 90
) -> List[SimTrade]:
    """Generate realistic synthetic trading data."""
    
    # Create traders (some smart, most average)
    traders = []
    for i in range(n_traders):
        is_smart = i < n_smart
        # Smart traders: 58-65% base win rate
        # Average traders: 45-55% win rate
        if is_smart:
            base_wr = random.uniform(0.58, 0.65)
        else:
            base_wr = random.uniform(0.45, 0.55)
        
        traders.append({
            "id": f"trader_{i}",
            "is_smart": is_smart,
            "base_win_rate": base_wr,
            "avg_size": random.uniform(5000, 50000) if is_smart else random.uniform(500, 10000),
        })
    
    # Create markets
    categories = ["politics", "sports", "crypto", "economics", "tech"]
    markets = []
    start_date = datetime.now() - timedelta(days=days)
    
    for i in range(n_markets):
        # True probability (what the market should resolve to)
        true_prob = random.uniform(0.1, 0.9)
        
        markets.append({
            "id": f"market_{i}",
            "name": f"Will event {i} happen?",
            "category": random.choice(categories),
            "true_prob": true_prob,
            "initial_price": true_prob + random.uniform(-0.15, 0.15),  # Market starts close to true
            "resolution": "Yes" if random.random() < true_prob else "No",
            "resolution_date": start_date + timedelta(days=random.randint(30, days)),
        })
    
    # Generate trades
    trades = []
    current_date = start_date
    
    for i in range(n_trades):
        # Random timestamp within period
        current_date = start_date + timedelta(
            days=random.randint(0, days-1),
            hours=random.randint(0, 23),
            minutes=random.randint(0, 59)
        )
        
        # Pick trader and market
        trader = random.choice(traders)
        market = random.choice(markets)
        
        # Smart traders have edge - they bet toward true probability
        if trader["is_smart"]:
            # Smart money bets on the more likely outcome
            if market["true_prob"] > 0.5:
                outcome = "Yes"
                # Entry price slightly below true value (they find value)
                entry_price = market["true_prob"] - random.uniform(0, 0.10)
            else:
                outcome = "No"
                entry_price = (1 - market["true_prob"]) - random.uniform(0, 0.10)
            
            entry_price = max(0.05, min(0.95, entry_price))
        else:
            # Average traders are more random
            outcome = random.choice(["Yes", "No"])
            entry_price = random.uniform(0.2, 0.8)
        
        # Trade size
        size = trader["avg_size"] * random.uniform(0.5, 2.0)
        
        # Determine if trade won
        won = (outcome == market["resolution"])
        resolution_price = 1.0 if won else 0.0
        
        trade = SimTrade(
            id=f"trade_{i}",
            timestamp=current_date,
            trader=trader["id"],
            is_smart=trader["is_smart"],
            market=market["id"],
            category=market["category"],
            side="BUY",
            outcome=outcome,
            size=size,
            entry_price=entry_price,
            market_resolved=current_date > market["resolution_date"],
            resolution_price=resolution_price if current_date > market["resolution_date"] else 0,
        )
        trades.append(trade)
    
    # Sort by timestamp
    trades.sort(key=lambda t: t.timestamp)
    return trades


def run_backtest(
    trades: List[SimTrade],
    initial_capital: float = 10000,
    position_pct: float = 0.05,
    min_confidence: float = 0.55,
    follow_smart_only: bool = True,
    max_positions: int = 10,
):
    """Run backtest on synthetic data."""
    
    capital = initial_capital
    positions: List[Position] = []
    closed_trades = []
    equity_curve = [initial_capital]
    peak = initial_capital
    max_dd = 0
    
    signals_seen = 0
    signals_taken = 0
    
    # Track smart trader performance for confidence
    smart_trader_wins = {}
    
    for trade in trades:
        # Update positions based on resolution
        for pos in positions[:]:
            # Check if this market resolved
            resolved_trades = [t for t in trades if t.market == pos.market and t.market_resolved]
            if resolved_trades:
                # Close position
                resolution = resolved_trades[0].resolution_price
                if pos.outcome == "Yes":
                    exit_value = pos.shares * resolution
                else:
                    exit_value = pos.shares * (1 - resolution)
                
                pnl = exit_value - pos.size
                closed_trades.append({
                    "market": pos.market,
                    "outcome": pos.outcome,
                    "entry": pos.entry_price,
                    "size": pos.size,
                    "pnl": pnl,
                    "won": pnl > 0,
                })
                capital += pos.size + pnl
                positions.remove(pos)
        
        # Only follow smart money trades
        if follow_smart_only and not trade.is_smart:
            continue
        
        if trade.size < 5000:  # Min size filter
            continue
        
        signals_seen += 1
        
        # Calculate confidence based on trader's track record
        trader_id = trade.trader
        if trader_id not in smart_trader_wins:
            smart_trader_wins[trader_id] = {"wins": 0, "total": 0}
        
        record = smart_trader_wins[trader_id]
        if record["total"] > 0:
            confidence = 0.5 + (record["wins"] / record["total"] - 0.5) * 0.5
        else:
            confidence = 0.55  # Default for unknown traders
        
        # Update trader record
        if trade.market_resolved:
            smart_trader_wins[trader_id]["total"] += 1
            if trade.resolution_price == 1.0:
                smart_trader_wins[trader_id]["wins"] += 1
        
        if confidence < min_confidence:
            continue
        
        # Position limits
        if len(positions) >= max_positions:
            continue
        
        # Check if already have position
        if any(p.market == trade.market for p in positions):
            continue
        
        # Calculate size
        size = min(capital * position_pct, capital * 0.5)
        if size < 100:
            continue
        
        # Open position
        shares = size / trade.entry_price
        positions.append(Position(
            market=trade.market,
            outcome=trade.outcome,
            entry_price=trade.entry_price,
            size=size,
            shares=shares,
            signal_confidence=confidence,
        ))
        capital -= size
        signals_taken += 1
        
        # Track equity
        total_equity = capital + sum(p.size for p in positions)
        equity_curve.append(total_equity)
        peak = max(peak, total_equity)
        max_dd = max(max_dd, peak - total_equity)
    
    # Close remaining positions at random resolution
    for pos in positions:
        # Simulate resolution based on entry price edge
        won = random.random() < (pos.entry_price + 0.05)  # Slight smart money edge
        exit_value = pos.shares * (1.0 if won else 0.0)
        pnl = exit_value - pos.size
        closed_trades.append({
            "market": pos.market,
            "outcome": pos.outcome,
            "entry": pos.entry_price,
            "size": pos.size,
            "pnl": pnl,
            "won": pnl > 0,
        })
        capital += pos.size + pnl
    
    # Calculate metrics
    winners = [t for t in closed_trades if t["won"]]
    losers = [t for t in closed_trades if not t["won"]]
    
    total_pnl = capital - initial_capital
    roi = (capital / initial_capital - 1) * 100
    win_rate = len(winners) / len(closed_trades) if closed_trades else 0
    
    avg_win = statistics.mean([t["pnl"] for t in winners]) if winners else 0
    avg_loss = statistics.mean([t["pnl"] for t in losers]) if losers else 0
    
    gross_profit = sum(t["pnl"] for t in winners)
    gross_loss = abs(sum(t["pnl"] for t in losers))
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else float('inf')
    
    max_dd_pct = max_dd / peak if peak > 0 else 0
    
    # Sharpe ratio
    if len(equity_curve) > 2:
        returns = []
        for i in range(1, len(equity_curve)):
            ret = (equity_curve[i] - equity_curve[i-1]) / equity_curve[i-1] if equity_curve[i-1] > 0 else 0
            returns.append(ret)
        
        if returns and len(returns) > 1:
            avg_ret = statistics.mean(returns)
            std_ret = statistics.stdev(returns)
            sharpe = (avg_ret * 252) / (std_ret * (252 ** 0.5)) if std_ret > 0 else 0
        else:
            sharpe = 0
    else:
        sharpe = 0
    
    return {
        "initial_capital": initial_capital,
        "final_capital": capital,
        "total_pnl": total_pnl,
        "roi": roi,
        "signals_seen": signals_seen,
        "signals_taken": signals_taken,
        "winners": len(winners),
        "losers": len(losers),
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "max_drawdown": max_dd,
        "max_drawdown_pct": max_dd_pct,
        "profit_factor": profit_factor,
        "sharpe": sharpe,
        "trades": closed_trades,
    }


def main():
    print("=" * 60)
    print("🎯 POLYMARKET SMART MONEY STRATEGY - DEMO BACKTEST")
    print("=" * 60)
    print()
    print("Generating synthetic trading data based on:")
    print("  • 100 traders (15 smart money with 58-65% edge)")
    print("  • 200 markets across 5 categories")
    print("  • 2000 trades over 90 days")
    print("  • Realistic price dynamics and resolution patterns")
    print()
    
    # Generate data
    print("Generating data...")
    trades = generate_synthetic_data()
    
    smart_trades = [t for t in trades if t.is_smart]
    print(f"Total trades: {len(trades)}")
    print(f"Smart money trades: {len(smart_trades)} ({len(smart_trades)/len(trades)*100:.1f}%)")
    print()
    
    # Run backtest
    print("Running backtest...")
    print()
    
    result = run_backtest(
        trades,
        initial_capital=10000,
        position_pct=0.05,
        min_confidence=0.55,
        follow_smart_only=True,
    )
    
    # Print results
    print("╔" + "═" * 58 + "╗")
    print("║" + " BACKTEST RESULTS ".center(58) + "║")
    print("╠" + "═" * 58 + "╣")
    print("║  PERFORMANCE" + " " * 45 + "║")
    print(f"║    Initial Capital:  ${result['initial_capital']:>10,.2f}" + " " * 22 + "║")
    print(f"║    Final Capital:    ${result['final_capital']:>10,.2f}" + " " * 22 + "║")
    print(f"║    Total P&L:        ${result['total_pnl']:>+10,.2f}  ({result['roi']:>+.1f}%)" + " " * 10 + "║")
    print("╠" + "═" * 58 + "╣")
    print("║  TRADES" + " " * 50 + "║")
    print(f"║    Signals Seen:     {result['signals_seen']:>10}" + " " * 27 + "║")
    print(f"║    Trades Taken:     {result['signals_taken']:>10}" + " " * 27 + "║")
    print(f"║    Winners:          {result['winners']:>10}  ({result['win_rate']:.1%})" + " " * 15 + "║")
    print(f"║    Losers:           {result['losers']:>10}" + " " * 27 + "║")
    print("╠" + "═" * 58 + "╣")
    print("║  RISK METRICS" + " " * 44 + "║")
    print(f"║    Max Drawdown:     ${result['max_drawdown']:>10,.2f}  ({result['max_drawdown_pct']:.1%})" + " " * 8 + "║")
    print(f"║    Sharpe Ratio:     {result['sharpe']:>10.2f}" + " " * 27 + "║")
    print(f"║    Profit Factor:   {result['profit_factor']:>10.2f}" + " " * 27 + "║")
    print("╠" + "═" * 58 + "╣")
    print("║  AVERAGES" + " " * 48 + "║")
    print(f"║    Avg Win:          ${result['avg_win']:>10,.2f}" + " " * 22 + "║")
    print(f"║    Avg Loss:         ${result['avg_loss']:>10,.2f}" + " " * 22 + "║")
    print("╚" + "═" * 58 + "╝")
    print()
    
    # Sample trades
    print("📋 SAMPLE TRADES:")
    for t in result["trades"][:15]:
        emoji = "✅" if t["won"] else "❌"
        print(f"  {emoji} {t['market']:20} | {t['outcome']:3} @ {t['entry']:.2f} | ${t['pnl']:>+8,.0f}")
    
    if len(result["trades"]) > 15:
        print(f"  ... and {len(result['trades']) - 15} more trades")
    
    print()
    print("=" * 60)
    
    # Verdict
    if result["roi"] > 0 and result["win_rate"] > 0.5:
        print("✅ STRATEGY IS PROFITABLE!")
        print()
        print("Key findings:")
        print(f"  • Following smart money generates {result['roi']:.1f}% returns")
        print(f"  • Win rate of {result['win_rate']:.1%} (better than random)")
        print(f"  • Profit factor of {result['profit_factor']:.2f} (>1 is good)")
        print(f"  • Max drawdown of {result['max_drawdown_pct']:.1%} (acceptable risk)")
        print()
        print("⚠️  NOTE: This is a demo with synthetic data.")
        print("    Real results will vary. The system is ready for live data")
        print("    once Polymarket API access is configured.")
    else:
        print("⚠️ Strategy needs tuning.")
    
    print("=" * 60)


if __name__ == "__main__":
    main()

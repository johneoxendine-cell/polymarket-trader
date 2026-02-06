#!/usr/bin/env python3
"""
Polymarket Trader CLI

Commands:
  monitor    - Start the real-time monitor
  collect    - Collect historical data
  backtest   - Run backtests
  analyze    - Analyze traders
  status     - Show system status
"""
import asyncio
import argparse
import logging
import sys
import os

# Add src to path
sys.path.insert(0, os.path.dirname(__file__))

from src.config import config
from src.services.database import Database
from src.services.polymarket_client import PolymarketClient
from src.services.data_collector import DataCollector
from src.signals.backtest import BacktestEngine
from src.models.entities import SignalStrength


def setup_logging(debug: bool = False):
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s"
    )


async def cmd_monitor(args):
    """Run the real-time monitor."""
    from src.main import PolymarketTrader
    from src.execution.executor import ExecutionMode
    
    mode = ExecutionMode(args.mode)
    
    trader = PolymarketTrader(
        execution_mode=mode,
        auto_execute=args.auto_execute,
        min_signal_strength=args.min_strength
    )
    
    print(f"Starting monitor in {mode.value} mode...")
    print(f"Min signal strength: {args.min_strength}")
    print(f"Auto-execute: {args.auto_execute}")
    print()
    
    try:
        await trader.start()
        
        while True:
            await asyncio.sleep(60)
            status = trader.get_status()
            print(
                f"[{status['monitor']['uptime_human']}] "
                f"Trades: {status['monitor']['trades_processed']} | "
                f"Signals: {status['monitor']['signals_generated']} | "
                f"Portfolio: ${status['portfolio'].get('total_value', 0):,.0f}"
            )
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        await trader.stop()


async def cmd_collect(args):
    """Collect historical data."""
    collector = DataCollector()
    
    print("Current data:")
    summary = collector.get_data_summary()
    for k, v in summary.items():
        print(f"  {k}: {v}")
    print()
    
    if args.full:
        print("Running full collection...")
        results = await collector.full_collection(
            trade_days=args.days,
            leaderboard_limit=args.traders
        )
    elif args.trades:
        print(f"Collecting trades from last {args.days} days...")
        results = {"trades": await collector.collect_recent_trades(days=args.days)}
    elif args.leaderboard:
        print(f"Analyzing top {args.traders} traders...")
        results = {"smart_traders": await collector.collect_leaderboard_traders(limit=args.traders)}
    elif args.resolutions:
        print("Checking market resolutions...")
        results = {"resolved": await collector.refresh_market_resolutions()}
    else:
        print("Specify --full, --trades, --leaderboard, or --resolutions")
        return
    
    print("\nResults:")
    for k, v in results.items():
        print(f"  {k}: {v}")
    
    print("\nUpdated data:")
    summary = collector.get_data_summary()
    for k, v in summary.items():
        print(f"  {k}: {v}")


async def cmd_backtest(args):
    """Run a backtest."""
    engine = BacktestEngine()
    
    # Check data
    db = Database()
    with db._conn() as conn:
        trade_count = conn.execute("SELECT COUNT(*) as cnt FROM trades").fetchone()["cnt"]
    
    if trade_count < 100:
        print(f"Warning: Only {trade_count} trades in database.")
        print("Run 'cli.py collect --full' first to gather historical data.")
        if not args.force:
            return
    
    print(f"Running backtest: {args.strategy}")
    print(f"  Initial capital: ${args.capital:,.0f}")
    print(f"  Min strength: {args.min_strength}")
    print(f"  Min confidence: {args.min_confidence}")
    print(f"  Position size: {args.position_size}%")
    print()
    
    result = await engine.run_backtest(
        strategy_name=args.strategy,
        initial_capital=args.capital,
        min_signal_strength=SignalStrength(args.min_strength),
        min_confidence=args.min_confidence,
        position_size_pct=args.position_size / 100,
        use_kelly=args.kelly,
        stop_loss_pct=args.stop_loss / 100,
        take_profit_pct=args.take_profit / 100,
    )
    
    print(result.summary())
    
    if args.verbose:
        print("\n=== TRADE LOG ===")
        for trade in result.trades[:20]:
            status = "✅" if trade.won else "❌"
            print(
                f"{status} {trade.market_name[:40]:40} | "
                f"{trade.outcome.value:3} @ {trade.entry_price:.2f} → {trade.exit_price or 0:.2f} | "
                f"${trade.pnl:+,.0f} ({trade.exit_reason})"
            )
        
        if len(result.trades) > 20:
            print(f"... and {len(result.trades) - 20} more trades")


async def cmd_analyze(args):
    """Analyze a trader."""
    client = PolymarketClient()
    db = Database()
    
    print(f"Analyzing trader: {args.wallet}")
    print()
    
    stats = await client.analyze_trader(args.wallet)
    db.save_trader_stats(stats)
    
    smart_emoji = "✅" if stats.is_smart_money else "❌"
    
    print(f"Address:          {stats.address}")
    print(f"Smart Money:      {smart_emoji} {stats.is_smart_money}")
    print()
    print(f"Win Rate:         {stats.win_rate:.1%}" if stats.win_rate else "Win Rate:         N/A")
    print(f"ROI:              {stats.roi:.1%}" if stats.roi else "ROI:              N/A")
    print(f"Total Volume:     ${stats.total_volume:,.0f}")
    print(f"Total P&L:        ${stats.total_pnl:+,.0f}")
    print()
    print(f"Markets Traded:   {stats.markets_traded}")
    print(f"Markets Won:      {stats.markets_won}")
    print(f"Markets Lost:     {stats.markets_lost}")
    print(f"Account Age:      {stats.account_age_days} days" if stats.account_age_days else "Account Age:      N/A")
    
    if stats.category_stats:
        print("\nPerformance by Category:")
        for cat, data in stats.category_stats.items():
            total = data.get("won", 0) + data.get("lost", 0)
            wr = data.get("won", 0) / total if total > 0 else 0
            print(f"  {cat}: {wr:.0%} win rate ({total} markets), ${data.get('pnl', 0):+,.0f}")
    
    await client.close()


async def cmd_status(args):
    """Show system status."""
    db = Database()
    
    print("=== POLYMARKET TRADER STATUS ===\n")
    
    # Data summary
    summary = DataCollector(db=db).get_data_summary()
    
    print("DATABASE:")
    print(f"  Trades:           {summary['trades']:,}")
    print(f"  Traders analyzed: {summary['traders_analyzed']:,}")
    print(f"  Smart traders:    {summary['smart_traders']:,}")
    print(f"  Markets tracked:  {summary['markets_tracked']:,}")
    print(f"  Markets resolved: {summary['markets_resolved']:,}")
    print(f"  Date range:       {summary['oldest_trade'] or 'N/A'} to {summary['newest_trade'] or 'N/A'}")
    print()
    
    # Active signals
    signals = db.get_active_signals()
    print(f"ACTIVE SIGNALS: {len(signals)}")
    for sig in signals[:5]:
        print(f"  [{sig.strength.value:12}] {sig.market_name[:40]} - {sig.recommended_outcome.value}")
    print()
    
    # Portfolio
    portfolio = db.get_portfolio()
    print("PORTFOLIO (Paper):")
    print(f"  Cash:             ${portfolio.get('cash', 0):,.2f}")
    print(f"  Positions:        ${portfolio.get('positions_value', 0):,.2f}")
    print(f"  Total Value:      ${portfolio.get('cash', 0) + portfolio.get('positions_value', 0):,.2f}")
    print(f"  Total P&L:        ${portfolio.get('total_pnl', 0):+,.2f}")
    print(f"  Trades Today:     {portfolio.get('trades_today', 0)}")
    print()
    
    # Config
    print("CONFIG:")
    print(f"  Min trade size:   ${config.min_trade_size:,.0f}")
    print(f"  Whale threshold:  ${config.whale_threshold:,.0f}")
    print(f"  Min win rate:     {config.min_win_rate:.0%}")
    print(f"  Min ROI:          {config.min_roi:.0%}")


async def cmd_api(args):
    """Run the API server."""
    from src.api.server import run_server
    run_server(host=args.host, port=args.port)


def main():
    parser = argparse.ArgumentParser(
        description="Polymarket Smart Money Trader",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  ./cli.py status                    # Show system status
  ./cli.py collect --full            # Collect all data
  ./cli.py backtest                  # Run backtest
  ./cli.py monitor --mode paper      # Start monitoring
  ./cli.py analyze 0x123...          # Analyze a trader
"""
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    
    subparsers = parser.add_subparsers(dest="command", help="Command to run")
    
    # Monitor command
    monitor_parser = subparsers.add_parser("monitor", help="Start real-time monitor")
    monitor_parser.add_argument("--mode", choices=["manual", "paper", "live"], default="paper")
    monitor_parser.add_argument("--auto-execute", action="store_true")
    monitor_parser.add_argument("--min-strength", choices=["weak", "moderate", "strong", "very_strong"], default="moderate")
    
    # Collect command
    collect_parser = subparsers.add_parser("collect", help="Collect historical data")
    collect_parser.add_argument("--full", action="store_true", help="Run full collection")
    collect_parser.add_argument("--trades", action="store_true", help="Collect trades only")
    collect_parser.add_argument("--leaderboard", action="store_true", help="Analyze leaderboard only")
    collect_parser.add_argument("--resolutions", action="store_true", help="Check resolutions only")
    collect_parser.add_argument("--days", type=int, default=30, help="Days of history")
    collect_parser.add_argument("--traders", type=int, default=200, help="Traders to analyze")
    
    # Backtest command
    backtest_parser = subparsers.add_parser("backtest", help="Run backtest")
    backtest_parser.add_argument("--strategy", default="smart_money_follow")
    backtest_parser.add_argument("--capital", type=float, default=10000)
    backtest_parser.add_argument("--min-strength", choices=["weak", "moderate", "strong", "very_strong"], default="moderate")
    backtest_parser.add_argument("--min-confidence", type=float, default=0.55)
    backtest_parser.add_argument("--position-size", type=float, default=5, help="Position size %%")
    backtest_parser.add_argument("--kelly", action="store_true", help="Use Kelly sizing")
    backtest_parser.add_argument("--stop-loss", type=float, default=25, help="Stop loss %%")
    backtest_parser.add_argument("--take-profit", type=float, default=50, help="Take profit %%")
    backtest_parser.add_argument("--verbose", "-v", action="store_true")
    backtest_parser.add_argument("--force", action="store_true", help="Run even with little data")
    
    # Analyze command
    analyze_parser = subparsers.add_parser("analyze", help="Analyze a trader")
    analyze_parser.add_argument("wallet", help="Wallet address to analyze")
    
    # Status command
    subparsers.add_parser("status", help="Show system status")
    
    # API command
    api_parser = subparsers.add_parser("api", help="Run API server")
    api_parser.add_argument("--host", default="0.0.0.0")
    api_parser.add_argument("--port", type=int, default=8000)
    
    args = parser.parse_args()
    
    if not args.command:
        parser.print_help()
        return
    
    setup_logging(args.debug)
    
    # Run command
    if args.command == "monitor":
        asyncio.run(cmd_monitor(args))
    elif args.command == "collect":
        asyncio.run(cmd_collect(args))
    elif args.command == "backtest":
        asyncio.run(cmd_backtest(args))
    elif args.command == "analyze":
        asyncio.run(cmd_analyze(args))
    elif args.command == "status":
        asyncio.run(cmd_status(args))
    elif args.command == "api":
        asyncio.run(cmd_api(args))


if __name__ == "__main__":
    main()

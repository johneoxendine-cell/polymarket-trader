# Polymarket Trader

**Smart money tracking and signal generation for Polymarket.**

Turn whale watching into actionable trading signals.

## Features

### 🎯 Signal Generation
- **Smart Money Detection** - Identifies traders with proven track records (win rate + ROI)
- **Consensus Detection** - Alerts when multiple smart traders bet the same way
- **Whale Alerts** - Tracks large trades ($25k+)
- **Category Expertise** - Recognizes traders with edge in specific markets (politics, sports, crypto)

### 📊 Accurate Win Rate
Unlike other tools, this calculates **actual** win rates from resolved market positions, not estimated from buy/sell activity.

### 💰 Position Sizing
- Kelly criterion-based sizing
- Risk management (stop loss, take profit, max drawdown)
- Daily trade limits

### 🔔 Notifications
- Telegram alerts with 1-tap trade links
- Discord webhooks
- Signal strength indicators (weak → very strong)

### 📈 Execution Modes
- **Manual** - Just alerts, you trade yourself
- **Paper** - Simulated trading to test strategies
- **Live** - Automated execution (requires API setup)

## Quick Start

```bash
# Clone and setup
cd ~/polymarket-trader
pip install -r requirements.txt

# Set environment variables
export TELEGRAM_BOT_TOKEN="your-bot-token"
export TELEGRAM_CHAT_ID="your-chat-id"

# Run the monitor
python -m src.main --mode paper
```

## Configuration

Key settings in `src/config.py`:

| Setting | Default | Description |
|---------|---------|-------------|
| `min_trade_size` | $5,000 | Minimum trade to track |
| `whale_threshold` | $25,000 | "Whale" trade size |
| `min_win_rate` | 55% | Minimum WR for smart money |
| `min_roi` | 10% | Minimum ROI for smart money |
| `min_resolved_markets` | 20 | Track record requirement |
| `kelly_fraction` | 0.25 | Position sizing (quarter Kelly) |
| `max_position_pct` | 10% | Max single position |
| `max_drawdown_pct` | 15% | Stop trading threshold |

## API

Run the REST API:

```bash
python -m src.api.server
```

Endpoints:

```
GET  /status              - System status
GET  /signals             - Active signals
GET  /signals/{id}        - Signal details
POST /signals/{id}/execute - Execute signal
GET  /traders             - Smart money list
GET  /traders/{wallet}    - Analyze trader
GET  /portfolio           - Portfolio summary
GET  /positions           - Open positions
POST /positions/{id}/close - Close position
GET  /trades              - Recent trades
POST /refresh-traders     - Force trader refresh
```

## Signal Strength

| Strength | Criteria |
|----------|----------|
| **Weak** | Single smart trader bet |
| **Moderate** | High WR trader OR $25k+ whale |
| **Strong** | 2+ smart traders OR very high WR + whale |
| **Very Strong** | 3+ smart traders consensus OR multiple whales |

## Architecture

```
src/
├── config.py           # Configuration
├── main.py             # Entry point
├── models/
│   └── entities.py     # Data models (Trade, Signal, etc.)
├── services/
│   ├── polymarket_client.py  # API client
│   ├── database.py           # SQLite persistence
│   ├── monitor.py            # Main monitoring loop
│   └── notifications.py      # Telegram/Discord
├── signals/
│   └── engine.py       # Signal generation logic
├── execution/
│   └── executor.py     # Trade execution
└── api/
    └── server.py       # REST API
```

## How It Works

1. **Poll** - Fetch recent trades from Polymarket API
2. **Filter** - Keep trades above minimum size
3. **Analyze** - Look up trader stats (win rate, ROI, category performance)
4. **Detect** - Check for smart money, consensus, or whale patterns
5. **Signal** - Generate signal with confidence score and position sizing
6. **Notify** - Send to Telegram/Discord
7. **Track** - Monitor signal performance

## Backlog

- [ ] WebSocket feed (replace polling)
- [ ] Historical backtesting
- [ ] Live trading via CLOB API
- [ ] Web dashboard
- [ ] More signal types (fade, momentum)
- [ ] Multi-wallet portfolio tracking

## Disclaimer

This is experimental software for educational purposes. Prediction markets involve risk. Do your own research. Not financial advice.

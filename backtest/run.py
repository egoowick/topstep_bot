import argparse
import asyncio
import os
from dotenv import load_dotenv

from backtest.engine import BacktestConfig, Backtester
from backtest.reporter import Reporter


def run():
    parser = argparse.ArgumentParser(description="Backtest TopstepX trading strategies")
    parser.add_argument("--strategy", "-s", default="aplus", help="Strategy name (from strategies/__init__.py)")
    parser.add_argument("--csv", help="Path to CSV file (instead of pulling from API)")
    parser.add_argument("--contract", "-c", default="CON.F.US.MNQ.M26", help="Contract symbol")
    parser.add_argument("--days", "-d", type=int, default=30, help="Days of historical data (API mode only)")
    parser.add_argument("--timeframe", "-tf", default="minute_1", help="Timeframe (minute_1, minute_5, minute_15, hour_1, daily)")
    parser.add_argument("--balance", "-b", type=float, default=100000, help="Starting account balance")
    parser.add_argument("--save", "-o", action="store_true", help="Save results to JSON")
    parser.add_argument("--output", type=str, default=None, help="Output JSON filename")
    args = parser.parse_args()

    load_dotenv()

    from strategies import get_strategy

    strategy_cls = get_strategy(args.strategy)

    config = BacktestConfig(
        strategy_name=args.strategy,
        contract_symbol=args.contract,
        account_id=os.getenv("TOPSTEP_ACCOUNT_ID", ""),
        days_back=args.days,
        timeframe=args.timeframe,
        initial_balance=args.balance,
        csv_path=args.csv or "",
    )

    backtester = Backtester(
        config=config,
        strategy_class=strategy_cls,
        username=os.getenv("TOPSTEP_USERNAME"),
        api_key=os.getenv("TOPSTEP_API_KEY"),
    )

    if args.csv:
        print(f"Source: CSV file — {args.csv}\n")
        backtester.load_csv(args.csv)
    else:
        print("Source: TopstepX API\n")
        asyncio.run(backtester.fetch_bars())

    backtester.run()
    reporter = Reporter(backtester.result, args.strategy)
    reporter.print_results()

    if args.save:
        path = reporter.save_json(args.output)
        print(f"Results saved to {path}")


if __name__ == "__main__":
    run()
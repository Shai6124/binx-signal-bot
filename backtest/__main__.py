import argparse
import asyncio
import logging
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import aiohttp

from backtest.data import (
    align_end_ms,
    load_all_symbols,
    resolve_symbols,
)
from backtest.engine import (
    BacktestParams,
    SignalJournal,
    SymbolSeries,
    build_triggers,
    run_sensitivity,
    run_walk_forward,
    simulate,
    write_json,
    write_report,
    write_trades_csv,
)
from backtest.metrics import (
    all_group_metrics,
    compute_metrics,
    format_metrics,
)
from config import validate_config
from core.signal_engine import StrategyConfig


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m backtest",
        description=(
            "Исторический бэктест сигнального бота: те же фильтры, "
            "что и в live-пайплайне."
        ),
    )
    parser.add_argument(
        "--days", type=int, default=30, help="глубина истории в днях"
    )
    parser.add_argument(
        "--end",
        default="",
        help="конец периода UTC в формате YYYY-MM-DD (по умолчанию сейчас)",
    )
    parser.add_argument(
        "--symbols",
        default="auto",
        help="'auto' или список через запятую: BTC-USDT,ETH-USDT",
    )
    parser.add_argument(
        "--top", type=int, default=12, help="сколько символов брать в auto"
    )
    parser.add_argument(
        "--mode",
        choices=("pump", "candle"),
        default="candle",
        help=(
            "candle = проверять каждый закрытый 5m бар (больше статистики); "
            "pump = живой триггер по 1m импульсу (ближе к live, но реже)"
        ),
    )
    parser.add_argument(
        "--tf",
        choices=("5m", "1h", "4h", "1d"),
        default="5m",
        help=(
            "таймфрейм анализа: 5m=скальп, 1h=интрадей, 4h=свинг, 1d=позиция; "
            "направление берётся со следующего старшего ТФ"
        ),
    )
    parser.add_argument(
        "--folds", type=int, default=4, help="walk-forward фолды (0 = выкл)"
    )
    parser.add_argument(
        "--sensitivity",
        action="store_true",
        help="прогнать one-factor-at-a-time чувствительность",
    )
    parser.add_argument(
        "--out", default="backtest_results", help="папка для отчётов"
    )
    parser.add_argument(
        "--cache", default="backtest_cache", help="папка кэша свечей"
    )
    parser.add_argument(
        "--source",
        choices=("bingx", "binance"),
        default="bingx",
        help=(
            "источник истории: bingx (5m только ~45 дней) или binance "
            "(годы 1m/5m для крипто-мажоров; синтетика BingX там отсутствует)"
        ),
    )
    parser.add_argument(
        "--refresh", action="store_true", help="перекачать историю"
    )
    parser.add_argument(
        "--concurrency", type=int, default=3, help="параллельных загрузок"
    )
    parser.add_argument("--score", type=int, default=None, help="score threshold")
    parser.add_argument("--min-adx", type=float, default=None)
    parser.add_argument("--max-entry-atr", type=float, default=None)
    parser.add_argument("--max-ob-atr", type=float, default=None)
    parser.add_argument(
        "--no-smc", action="store_true", help="отключить SMC в прогоне"
    )
    parser.add_argument(
        "--max-risk-pct",
        type=float,
        default=None,
        help=(
            "лимит ширины стопа в % от цены (по умолчанию из config = 3%). "
            "На старших ТФ дневной ATR шире: для 4h попробуйте 5-6, "
            "для 1d — 8-10. Это геометрия стопа, а не риск на счёт: "
            "PnL считается в R"
        ),
    )
    parser.add_argument(
        "--max-active", type=int, default=None, help="лимит активных сделок"
    )
    parser.add_argument(
        "--max-per-hour", type=int, default=None, help="лимит сигналов в час"
    )
    parser.add_argument(
        "--tp1-stop-fraction",
        type=float,
        default=None,
        help=(
            "куда переносить стоп после TP1: "
            "0 = безубыток (вход), 0.5 = середина вход→TP1"
        ),
    )
    parser.add_argument(
        "--tp2-stop-fraction",
        type=float,
        default=None,
        help="вин-стоп после TP2: 0 = выкл, 0.5 = середина вход→TP2",
    )
    parser.add_argument(
        "--commission-pct",
        type=float,
        default=None,
        help=(
            "комиссия туда+обратно в %% от цены (BingX taker≈0.05% за сторону, "
            "итого ~0.1). Вычитается из PnL каждой сделки в R"
        ),
    )
    parser.add_argument(
        "--slippage-pct",
        type=float,
        default=None,
        help=(
            "adverse-проскальзывание в %% от цены: на входе (маркет по "
            "импульсу) и на стоп/экспир-выходах (TP-выходы без слиппа). "
            "Реалистично 0.03–0.1% для мажоров"
        ),
    )
    # TTL scales with the analysis timeframe: a 4h swing trade needs
    # days, not hours.  Users can override with --ttl-hours.
    ttl_default = {"5m": 8.0, "1h": 48.0, "4h": 168.0, "1d": 672.0}
    parser.add_argument(
        "--ttl-hours",
        type=float,
        default=None,
        help=(
            "TTL сделок в часах (по умолчанию: 8ч для 5m, 48ч для 1h, "
            "168ч для 4h, 672ч для 1d)"
        ),
    )
    parser.add_argument(
        "--be-on-candle",
        action="store_true",
        help=(
            "ранний безубыток: стоп на вход сразу после ПЕРВОЙ свечи, "
            "закрывшейся в сторону сделки (не ждём касания TP1)"
        ),
    )
    parser.add_argument(
        "--be-at-r",
        type=float,
        default=None,
        help=(
            "безубыток по дистанции: стоп на вход, как только цена прошла "
            "в нашу сторону N рисков (N=0.5 или 1.0). 0/нет = выкл"
        ),
    )
    parser.add_argument(
        "--no-journal",
        action="store_true",
        help="не писать signals.csv (быстрее и меньше файл)",
    )
    return parser.parse_args(argv)


def _end_ms(value: str) -> int:
    now = align_end_ms()
    if not value:
        return now
    parsed = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    # The user names the last day; use the end of that UTC day.
    end = int(parsed.timestamp() * 1000) + 86_400_000
    end = align_end_ms(end)
    if end > now:
        print(
            f"--end в будущем: история после {now} недоступна, "
            "обрезаю до текущего момента.",
            file=sys.stderr,
        )
        return now
    return end


async def _run(args: argparse.Namespace) -> int:
    validate_config(require_telegram=False)
    if args.days <= 0:
        raise SystemExit("--days должен быть > 0")
    if args.folds < 0:
        raise SystemExit("--folds не может быть отрицательным")

    if args.source == "binance":
        # Keep Binance candles in a separate cache so they never mix with
        # BingX history for the same symbol.
        if args.cache == "backtest_cache":
            args.cache = "backtest_cache_binance"
        for symbol in args.symbols.split(","):
            symbol = symbol.strip().upper()
            if not symbol or symbol == "AUTO":
                continue
            if symbol.startswith(("NCFX", "NCSI", "NCSK", "NCCO")):
                raise SystemExit(
                    f"{symbol}: синтетика BingX на Binance не существует. "
                    "Для неё доступен только --source bingx."
                )

    end_ms = _end_ms(args.end)
    start_ms = end_ms - args.days * 86_400_000
    # Intervals depend on the analysis timeframe: each mode needs the
    # analysis candles plus the higher-timeframe direction data.
    if args.mode == "pump":
        intervals = ("1m", "5m", "15m", "1h")
    elif args.tf == "5m":
        intervals = ("5m", "15m", "1h")
    elif args.tf == "1h":
        intervals = ("1h", "4h")
    elif args.tf == "4h":
        intervals = ("4h", "1d")
    elif args.tf == "1d":
        intervals = ("1d",)
    else:
        raise SystemExit(f"Неподдерживаемый --tf: {args.tf}")

    timeout = aiohttp.ClientTimeout(total=90)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        symbols = await resolve_symbols(session, args.symbols, args.top)
        if not symbols:
            print("Не удалось получить список символов.", file=sys.stderr)
            return 2
        print(
            f"Загрузка {len(symbols)} символов за {args.days} дней "
            f"({args.mode})..."
        )
        data = await load_all_symbols(
            session,
            symbols,
            args.days,
            end_ms,
            args.cache,
            refresh=args.refresh,
            intervals=intervals,
            concurrency=args.concurrency,
            source=args.source,
        )

    series_by_symbol: dict[str, SymbolSeries] = {}
    for symbol, item in data.items():
        try:
            series_by_symbol[symbol] = SymbolSeries(
                symbol,
                item,
                args.mode,
                tf=args.tf,
                feature_max_entry_atr=max(1.5, args.max_entry_atr or 0.0),
            )
        except (ValueError, KeyError) as exc:
            print(f"{symbol}: {exc}", file=sys.stderr)

    if not series_by_symbol:
        print("Нет данных для бэктеста.", file=sys.stderr)
        return 2

    config_overrides: dict = {}
    if args.score is not None:
        config_overrides["score_threshold"] = args.score
    if args.min_adx is not None:
        config_overrides["min_adx"] = args.min_adx
    if args.max_entry_atr is not None:
        config_overrides["max_entry_atr"] = args.max_entry_atr
    if args.max_ob_atr is not None:
        config_overrides["max_ob_atr"] = args.max_ob_atr
    if args.no_smc:
        config_overrides["use_smc"] = False
    base_config = StrategyConfig()
    if args.max_risk_pct is not None:
        if not (0 < args.max_risk_pct <= 20):
            raise SystemExit("--max-risk-pct должен быть в диапазоне (0, 20]")
        config_overrides["levels"] = replace(
            base_config.levels, max_risk_pct=args.max_risk_pct
        )
    config = replace(base_config, **config_overrides)

    params = BacktestParams(
        start_ms=start_ms,
        end_ms=end_ms,
        trigger_mode=args.mode,
        analysis_tf=args.tf,
        ttl_hours=(
            args.ttl_hours
            if args.ttl_hours is not None
            else {"5m": 8.0, "1h": 48.0, "4h": 168.0, "1d": 672.0}.get(
                args.tf, 8.0
            )
        ),
    )
    params_overrides: dict = {}
    if args.max_active is not None:
        params_overrides["max_active"] = args.max_active
    if args.max_per_hour is not None:
        params_overrides["max_signals_per_hour"] = args.max_per_hour
    if args.tp1_stop_fraction is not None:
        if not (0.0 <= args.tp1_stop_fraction <= 1.0):
            raise SystemExit("--tp1-stop-fraction должен быть в диапазоне 0..1")
        params_overrides["tp1_stop_fraction"] = args.tp1_stop_fraction
    if args.tp2_stop_fraction is not None:
        if not (0.0 <= args.tp2_stop_fraction <= 1.0):
            raise SystemExit("--tp2-stop-fraction должен быть в диапазоне 0..1")
        params_overrides["tp2_stop_fraction"] = args.tp2_stop_fraction
    if params_overrides:
        params = replace(params, **params_overrides)
    if args.commission_pct is not None:
        if not (0 <= args.commission_pct <= 1):
            raise SystemExit("--commission-pct должен быть в диапазоне 0..1 (%)")
        params = replace(
            params, commission_round_trip_pct=args.commission_pct
        )
    if args.slippage_pct is not None:
        if not (0 <= args.slippage_pct <= 1):
            raise SystemExit("--slippage-pct должен быть в диапазоне 0..1 (%)")
        params = replace(params, slippage_pct=args.slippage_pct)
    if args.be_on_candle:
        params = replace(params, be_after_favorable_candle=True)
    if args.be_at_r is not None:
        if not (0 <= args.be_at_r <= 10):
            raise SystemExit("--be-at-r должен быть в диапазоне 0..10 (R)")
        params = replace(params, be_at_r=args.be_at_r)

    print("Построение сигналов (индикаторы + SMC + уровни)...")
    triggers = build_triggers(series_by_symbol, params)
    print(f"Триггеров: {len(triggers)}")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    journal = None
    if not args.no_journal:
        journal = SignalJournal(out_dir / "signals.csv")
    try:
        trades = simulate(
            series_by_symbol, triggers, config, params, journal
        )
    finally:
        if journal is not None:
            journal.close()

    metrics = compute_metrics(trades)
    groups = all_group_metrics(trades)
    print("\n" + format_metrics(metrics) + "\n")

    walk_forward_rows: list[dict] = []
    walk_forward_trades = []
    if args.folds >= 2:
        print(f"Walk-forward: {args.folds} фолдов...")
        walk_forward_rows, walk_forward_trades = run_walk_forward(
            series_by_symbol,
            triggers,
            config,
            params,
            args.folds,
        )

    sensitivity_rows: list[dict] = []
    if args.sensitivity:
        print("Чувствительность параметров...")
        sensitivity_rows = run_sensitivity(
            series_by_symbol, triggers, config, params
        )

    write_trades_csv(out_dir / "trades.csv", trades)
    payload = {
        "period": {
            "start": datetime.fromtimestamp(
                start_ms / 1000, tz=timezone.utc
            ).isoformat(),
            "end": datetime.fromtimestamp(
                end_ms / 1000, tz=timezone.utc
            ).isoformat(),
            "days": args.days,
        },
        "mode": args.mode,
        "symbols": sorted(series_by_symbol),
        "config": {
            "score_threshold": config.score_threshold,
            "min_adx": config.min_adx,
            "max_rsi_up": config.max_rsi_up,
            "min_rsi_down": config.min_rsi_down,
            "max_entry_atr": config.max_entry_atr,
            "max_ob_atr": config.max_ob_atr,
            "use_smc": config.use_smc,
            "max_risk_pct": config.levels.max_risk_pct,
            "min_rr": config.levels.min_rr,
        },
        "triggers": len(triggers),
        "metrics": metrics,
        "groups": groups,
        "walk_forward": walk_forward_rows,
        "walk_forward_aggregate": (
            compute_metrics(walk_forward_trades) if walk_forward_trades else {}
        ),
        "sensitivity": sensitivity_rows,
    }
    write_json(out_dir / "metrics.json", payload)
    write_report(
        out_dir / "report.md",
        symbols=sorted(series_by_symbol),
        mode=args.mode,
        days=args.days,
        config=config,
        params=params,
        metrics=metrics,
        groups=groups,
        walk_forward=walk_forward_rows,
        walk_forward_aggregate=payload["walk_forward_aggregate"] or None,
        sensitivity=sensitivity_rows,
        trigger_count=len(triggers),
    )

    print(f"Готово: {out_dir.resolve()}")
    print("  report.md      — читаемый отчёт")
    print("  metrics.json   — все метрики и разбивки")
    print("  trades.csv     — сделки с MAE/MFE и признаками")
    if journal is not None:
        print("  signals.csv    — все триггеры и причины отказа")
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = _parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())

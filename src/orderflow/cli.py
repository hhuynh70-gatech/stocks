"""Command-line interface for Stage 1 Order Flow Research."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from orderflow.config import load_config
from orderflow.data import (
    DailyChartRepository,
    DatabentoIngestor,
    DownloadManifest,
    HybridGapperScreener,
    PremarketScanner,
    load_csv_watchlist,
    save_candidates_csv,
    save_premarket_scan_csv,
)
from orderflow.models import FloatTier, GainTier, GapperCandidate
from orderflow.research import ResearchPipeline
from orderflow.storage import GoogleSheetsClient, QuestDBClient


def _candidates_from_csv(path: Path, cfg) -> list[GapperCandidate]:
    df = pd.read_csv(path)
    if "gain_tier" not in df.columns:
        return load_csv_watchlist(path, cfg.screener)
    cands: list[GapperCandidate] = []
    for row in df.to_dict(orient="records"):
        cands.append(
            GapperCandidate(
                trade_date=str(row["trade_date"]),
                symbol=str(row["symbol"]).upper(),
                prev_close=float(row.get("prev_close") or 0.0),
                open_price=float(row.get("open_price") or 0.0),
                high_price=float(row.get("high_price") or 0.0),
                close_price=float(row.get("close_price") or 0.0),
                volume=int(row.get("volume") or 0),
                dollar_volume=float(row.get("dollar_volume") or 0.0),
                gain_pct=float(row.get("gain_pct") or 0.0),
                gain_tier=GainTier(row.get("gain_tier") or GainTier.MANUAL.value),
                float_shares=(
                    None if pd.isna(row.get("float_shares")) else float(row["float_shares"])
                ),
                float_tier=FloatTier(row.get("float_tier") or FloatTier.UNKNOWN.value),
                priority_rank=int(row.get("priority_rank") or 999),
                source=str(row.get("source") or "csv"),
                notes=str(row.get("notes") or ""),
            )
        )
    return cands


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="orderflow",
        description="Stage 1 Low-Float Order Flow & Market State Research CLI",
    )
    parser.add_argument("--root", type=Path, default=None, help="Project root directory")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show masked API keys, local spend, and QuestDB status")

    p_screen = sub.add_parser("screen", help="Screen low-float gainers via Alpaca + free float")
    p_screen.add_argument("--start", required=True, help="Start date YYYY-MM-DD")
    p_screen.add_argument("--end", required=True, help="End date YYYY-MM-DD")
    p_screen.add_argument("--symbols", nargs="*", default=None, help="Optional subset of symbols")
    p_screen.add_argument("--allow-unknown-float", action="store_true")
    p_screen.add_argument("--out", type=Path, default=None)

    p_pm = sub.add_parser(
        "scan-premarket",
        help="Scan premarket (04:00-09:30 ET) SIP spikes >= min_gain_pct vs prior close",
    )
    p_pm.add_argument("--date", default=None, help="Single trade date YYYY-MM-DD (default: today ET)")
    p_pm.add_argument("--start", default=None, help="Backfill start date YYYY-MM-DD")
    p_pm.add_argument("--end", default=None, help="Backfill end date YYYY-MM-DD")
    p_pm.add_argument("--symbols", nargs="*", default=None, help="Optional subset of symbols")
    p_pm.add_argument("--out", type=Path, default=None, help="Optional output CSV path")
    p_pm.add_argument(
        "--write-sheet",
        action="store_true",
        help="Upsert results into Google Sheets rolling tab `premarket_scans`",
    )

    p_ingest = sub.add_parser("ingest", help="Cost-check or download Databento tbbo ticks")
    p_ingest.add_argument("--watchlist", type=Path, required=True, help="Screened CSV or watchlist CSV")
    p_ingest.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional max number of top-ranked candidates to check/download",
    )
    p_ingest.add_argument(
        "--execute",
        action="store_true",
        help="Actually download approved symbols (omit for dry-run cost estimate)",
    )

    p_daily = sub.add_parser("daily", help="Fetch and cache multi-day daily OHLCV chart")
    p_daily.add_argument("--symbol", required=True)
    p_daily.add_argument("--date", required=True, help="End date YYYY-MM-DD")
    p_daily.add_argument("--refresh", action="store_true")

    p_analyze = sub.add_parser("analyze", help="Compute bars, states, orderflow score, and odds")
    p_analyze.add_argument("--symbol", required=True)
    p_analyze.add_argument("--date", required=True)
    p_analyze.add_argument("--horizon", type=int, default=300, help="Summary horizon in seconds")

    p_qdb = sub.add_parser("load-questdb", help="Load cached ticks & states into local QuestDB")
    p_qdb.add_argument("--symbol", required=True)
    p_qdb.add_argument("--date", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config(project_root=args.root)

    if args.command == "status":
        manifest = DownloadManifest(cfg.storage.manifest_db_path)
        qdb = QuestDBClient(cfg.secrets)
        print("Secrets summary (masked):", cfg.secrets.masked_summary())
        print(
            f"Databento budget: spent ${manifest.total_spent_usd():.4f} / "
            f"${cfg.databento.budget.max_total_spend_usd:.2f} cap "
            f"(datasets={cfg.databento.bundle_name} [{len(cfg.databento.active_datasets)} venues], schema={cfg.databento.schema_name})"
        )
        qdb_ok, qdb_msg = qdb.health_detail()
        print(f"QuestDB reachable: {qdb_ok} ({qdb_msg})")
        return 0

    if args.command == "screen":
        screener = HybridGapperScreener(cfg)
        cands = screener.screen(
            start_date=args.start,
            end_date=args.end,
            symbols=args.symbols,
            allow_unknown_float=args.allow_unknown_float,
        )
        out_path = args.out or (cfg.storage.processed_dir / "candidates.csv")
        save_candidates_csv(cands, out_path)
        print(f"Screened {len(cands)} candidates -> {out_path}")
        if cands:
            preview = pd.DataFrame([c.model_dump(mode="json") for c in cands[:15]])
            print(
                preview[
                    [
                        "priority_rank",
                        "trade_date",
                        "symbol",
                        "gain_pct",
                        "gain_tier",
                        "float_tier",
                        "volume",
                        "dollar_volume",
                    ]
                ].to_string(index=False)
            )
        return 0

    if args.command == "scan-premarket":
        today_et = datetime.now(ZoneInfo(cfg.timezone)).strftime("%Y-%m-%d")
        if args.start:
            start_date = args.start
            end_date = args.end or args.start
        else:
            start_date = args.date or today_et
            end_date = start_date

        scanner = PremarketScanner(cfg)
        rows = scanner.scan(
            start_date=start_date,
            end_date=end_date,
            symbols=args.symbols,
        )

        out_dir = cfg.project_root / cfg.premarket_scanner.output_dir
        if args.out is not None:
            out_path = args.out
        elif start_date == end_date:
            out_path = out_dir / f"{start_date}.csv"
        else:
            out_path = out_dir / f"{start_date}_to_{end_date}.csv"

        save_premarket_scan_csv(rows, out_path)
        print(f"Premarket scan ({start_date}..{end_date}): {len(rows)} rows -> {out_path}")
        if rows:
            preview = pd.DataFrame([r.model_dump(mode="json") for r in rows[:25]])
            print(preview.to_string(index=False))

        if args.write_sheet:
            if rows:
                sheets = GoogleSheetsClient.from_secrets(cfg.secrets)
                total = sheets.upsert_scan_rows(rows, tab_name=cfg.premarket_scanner.sheet_tab_name)
                print(
                    f"Synced {len(rows)} scanned row(s) (append-only dedup) into Google Sheet tab "
                    f"'{cfg.premarket_scanner.sheet_tab_name}' ({total} total data rows)."
                )
            else:
                print("No premarket scan rows found; skipping Google Sheet sync.")
        return 0

    if args.command == "ingest":
        cands = _candidates_from_csv(args.watchlist, cfg)
        if args.limit is not None and args.limit > 0:
            cands = sorted(cands, key=lambda c: c.priority_rank)[: args.limit]
        ingestor = DatabentoIngestor(cfg)
        estimates = ingestor.download_approved(cands, execute=bool(args.execute))
        df = pd.DataFrame([e.model_dump(mode="json") for e in estimates])
        mode = "EXECUTED" if args.execute else "DRY-RUN (pass --execute to download)"
        print(f"[{mode}] Cost & Budget Evaluation:")
        if not df.empty:
            print(df.to_string(index=False))
        return 0

    if args.command == "daily":
        repo = DailyChartRepository(cfg)
        df = repo.fetch_daily_chart(args.symbol, args.date, force_refresh=bool(args.refresh))
        print(f"Daily bars cached for {args.symbol.upper()} ({len(df)} rows)")
        if not df.empty:
            print(df.tail(10).to_string(index=False))
        return 0

    if args.command == "analyze":
        ingestor = DatabentoIngestor(cfg)
        ticks = ingestor.load_cached_ticks(args.symbol, args.date)
        pipeline = ResearchPipeline(cfg)
        segments = pipeline.analyze_ticks(ticks, symbol=args.symbol, trade_date=args.date)
        out_path = pipeline.save_segments(segments, args.symbol, args.date)
        odds = pipeline.summarize_odds(segments, horizon_sec=args.horizon)
        print(f"Saved {len(segments)} state segments -> {out_path}")
        if not odds.empty:
            print(f"\nLong/Short Odds ({args.horizon}s horizon):")
            print(odds.head(20).to_string(index=False))
        return 0

    if args.command == "load-questdb":
        ingestor = DatabentoIngestor(cfg)
        ticks = ingestor.load_cached_ticks(args.symbol, args.date)
        pipeline = ResearchPipeline(cfg)
        segments = pipeline.analyze_ticks(ticks, symbol=args.symbol, trade_date=args.date)

        qdb = QuestDBClient(cfg.secrets)
        n_ticks = qdb.ingest_ticks_ilp(ticks, symbol=args.symbol.upper(), trade_date=args.date)
        n_states = qdb.ingest_states_ilp(segments)
        print(f"Loaded {n_ticks} ticks and {n_states} state segments into QuestDB.")
        print("Sample ASOF JOIN query:\n", qdb.sample_asof_query(args.symbol.upper(), args.date))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

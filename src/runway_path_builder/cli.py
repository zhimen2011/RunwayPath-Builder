"""Command line interface for the runway path area builder."""

from __future__ import annotations

import argparse
from pathlib import Path

from runway_path_builder.exporters.kml_exporter import export_path_area_kml
from runway_path_builder.parsers.nav_database import create_nav_parser
from runway_path_builder.services.runway_path_area import (
    PathAreaParameters,
    build_departure_path_area,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="从导航数据库生成跑道起飞航径区 KML")
    parser.add_argument("--nav-db", help="导航数据库路径，支持 SQLite 或 OneNav+ CSV")
    parser.add_argument("--sqlite", help="兼容旧参数：SQLite 导航数据库路径")
    parser.add_argument("--airport", required=True, help="机场 ICAO，例如 ZGSZ")
    parser.add_argument("--runway", required=True, help="跑道号，例如 15 或 16L")
    parser.add_argument("--output", required=True, help="输出 KML 路径")
    parser.add_argument("--length-m", type=float, default=100_000.0, help="航径区长度，单位米")
    parser.add_argument("--initial-half-width-m", type=float, default=90.0, help="起点半宽，单位米")
    parser.add_argument("--splay-ratio", type=float, default=0.125, help="扩张率，例如 0.125 表示 12.5%")
    parser.add_argument("--max-half-width-m", type=float, default=900.0, help="最大半宽，单位米")
    parser.add_argument("--step-m", type=float, default=250.0, help="中心线采样间距，单位米")
    parser.add_argument("--offset-magnetic-bearing", type=float, help="可选：偏置后的磁方位，单位度")
    parser.add_argument("--clearway-length-m", type=float, default=0.0, help="可选：净空道距离，单位米")
    return parser


def main(argv: list[str] | None = None) -> int:
    arg_parser = build_arg_parser()
    args = arg_parser.parse_args(argv)
    nav_db_path = args.nav_db or args.sqlite
    if not nav_db_path:
        arg_parser.error("请通过 --nav-db 指定导航数据库路径")

    params = PathAreaParameters(
        length_m=args.length_m,
        initial_half_width_m=args.initial_half_width_m,
        splay_ratio=args.splay_ratio,
        max_half_width_m=args.max_half_width_m,
        step_m=args.step_m,
    )

    with create_nav_parser(nav_db_path) as parser:
        airport = parser.get_airport(args.airport)
        context = parser.get_departure_runway_context(args.airport, args.runway)

    area = build_departure_path_area(
        context,
        params,
        offset_magnetic_bearing_deg=args.offset_magnetic_bearing,
        magnetic_variation_deg=airport.magnetic_variation,
        clearway_length_m=args.clearway_length_m,
    )
    output = export_path_area_kml(area, Path(args.output))
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

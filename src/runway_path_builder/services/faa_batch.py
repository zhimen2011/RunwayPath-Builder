"""Independent FAA ASN queries and atomic per-point obstacle checking."""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterator, Sequence

from runway_path_builder.parsers.faa_case import (
    FaaAsnInput,
    FaaCaseRecord,
    fetch_faa_case,
    parse_faa_asn_input,
)
from runway_path_builder.parsers.nav_database import NavQueryContext, NavDatabaseChangedError
from runway_path_builder.services.obstacle_check import (
    NearbyAirportHorizontalSearchResult,
    NearbyAirportManualFtMatch,
    NearbyAirportManualFtSearchResult,
    NearbySearchDatabase,
    locate_manual_ft_obstacle_nearby_databases,
    locate_manual_point_nearby_databases,
    retain_screening_diagnostics,
)
from runway_path_builder.services.runway_path_area import PathAreaParameters
from runway_path_builder.storage.eosid_route_store import StoredEosidRoute


ProgressCallback = Callable[[int, str], None]
CancelCheck = Callable[[], bool]


@dataclass(frozen=True)
class FaaBatchItem:
    """One ASN's query, screening, chosen elevation and calculation state."""

    asn: str
    record: FaaCaseRecord | None = None
    query_error: str = ""
    screening: NearbyAirportHorizontalSearchResult | None = None
    screening_error: str = ""
    elevation_ft: float | None = None
    height_overridden: bool = False
    final_result: NearbyAirportManualFtSearchResult | None = None
    final_error: str = ""

    @property
    def query_status(self) -> str:
        if self.record is not None:
            return "查询成功"
        return "查询失败" if self.query_error else "未查询"

    @property
    def screening_status(self) -> str:
        if self.record is None:
            return "待查询"
        if self.screening_error:
            return "初筛失败，需复核"
        if self.screening is None:
            return "待初筛"
        if self.screening.matches:
            return "命中航径区，检索不完整需复核" if self.warnings else "命中航径区"
        return "检索不完整，需复核" if self.warnings else "当前检索范围内未命中"

    @property
    def height_status(self) -> str:
        if self.screening is None:
            return "待初筛"
        if not self.screening.matches:
            return "需复核" if self.warnings else "无需计算"
        if self.elevation_ft is None:
            return "待补总高"
        if self.final_error:
            return "计算失败"
        if self.final_result is None:
            return "待计算"
        return "已计算，需复核" if self.final_result.manual_reviews or self.warnings else "已计算"

    @property
    def warnings(self) -> str:
        messages: list[str] = []
        for result in (self.screening, self.final_result):
            if result is not None:
                messages.extend(result.search_warnings)
        return "；".join(dict.fromkeys(messages))


@dataclass(frozen=True)
class FaaBatchSnapshot:
    """The navigation priority, area parameters and routes used at screening."""

    databases: tuple[NearbySearchDatabase, ...]
    parameters: PathAreaParameters
    eosid_routes: tuple[StoredEosidRoute, ...]


@dataclass(frozen=True)
class FaaBatchResult:
    """A complete batch audit; export selection never removes audit items."""

    original_input: str
    normalized_input: str
    items: tuple[FaaBatchItem, ...]
    snapshot: FaaBatchSnapshot | None = None
    cancelled: bool = False
    export_selection: tuple[tuple[str, str, int], ...] | None = None

    @classmethod
    def from_input(cls, value: str | FaaAsnInput) -> FaaBatchResult:
        parsed = value if isinstance(value, FaaAsnInput) else parse_faa_asn_input(value)
        return cls(parsed.original_input, parsed.normalized_input, tuple(FaaBatchItem(asn) for asn in parsed.asns))

    @property
    def has_matches(self) -> bool:
        return any(item.screening is not None and item.screening.matches for item in self.items)

    @property
    def matches(self) -> list[NearbyAirportManualFtMatch]:
        return [match for _, _, result in self.iter_final_results() for match in result.matches]

    @property
    def manual_reviews(self) -> list[NearbyAirportManualFtMatch]:
        return [match for _, _, result in self.iter_final_results() for match in result.manual_reviews]

    @property
    def has_manual_reviews(self) -> bool:
        return bool(self.manual_reviews)

    @property
    def summary(self) -> str:
        hits = sum(bool(item.screening and item.screening.matches) for item in self.items)
        misses = sum(
            item.screening is not None and not item.screening.matches and not item.warnings
            for item in self.items
        )
        incomplete = sum(
            bool(item.screening_error)
            or bool(item.screening is not None and not item.screening.matches and item.warnings)
            for item in self.items
        )
        failed = sum(item.record is None and bool(item.query_error) for item in self.items)
        pending_query = sum(item.record is None and not item.query_error for item in self.items)
        pending_screening = sum(
            item.record is not None and item.screening is None and not item.screening_error for item in self.items
        )
        missing_heights = sum(
            bool(item.screening and item.screening.matches) and item.elevation_ft is None for item in self.items
        )
        pending_heights = sum(
            bool(item.screening and item.screening.matches) and item.elevation_ft is not None
            and item.final_result is None and not item.final_error for item in self.items
        )
        failed_heights = sum(bool(item.final_error) for item in self.items)
        parts = [f"共 {len(self.items)} 个编号", f"{hits} 个命中", f"{misses} 个未命中"]
        for count, label in (
            (incomplete, "个检索不完整需复核"), (failed, "个查询失败"),
            (pending_query, "个未查询"), (pending_screening, "个待初筛"),
            (missing_heights, "个待补总高"), (pending_heights, "个待计算"), (failed_heights, "个计算失败"),
        ):
            if count:
                parts.append(f"{count} {label}")
        hit_rows = sum(len(item.screening.matches) for item in self.items if item.screening is not None)
        suffix = "（已取消，保留已完成查询）" if self.cancelled else ""
        if any((failed, pending_query, incomplete, pending_screening, missing_heights, pending_heights,
                failed_heights)) or any(item.warnings for item in self.items):
            suffix = "；部分完成" + suffix
        return "，".join(parts) + f"；命中航径区 {hit_rows} 条" + suffix

    def iter_final_results(self) -> Iterator[tuple[int, FaaBatchItem, NearbyAirportManualFtSearchResult]]:
        """Yield selected detail rows with their original ASN and item index."""
        selected = set(self.export_selection) if self.export_selection is not None else None
        for item_index, item in enumerate(self.items):
            result = item.final_result
            if result is None:
                continue
            if selected is not None:
                matches = [row for index, row in enumerate(result.matches) if (item.asn, "matches", index) in selected]
                reviews = [
                    row for index, row in enumerate(result.manual_reviews)
                    if (item.asn, "manual_reviews", index) in selected
                ]
                if not matches and not reviews:
                    continue
                result = replace(result, matches=matches, manual_reviews=reviews)
            yield item_index, item, result


def query_faa_batch(
    batch: FaaBatchResult,
    *,
    retry_only: bool = False,
    progress_callback: ProgressCallback | None = None,
    cancel_check: CancelCheck | None = None,
) -> FaaBatchResult:
    """Query sequentially, retaining completed records if cancellation is requested."""
    items = list(batch.items)
    targets = [index for index, item in enumerate(items) if not retry_only or item.record is None]
    if not retry_only:
        items = [
            FaaBatchItem(item.asn, elevation_ft=item.elevation_ft if item.height_overridden else None,
                         height_overridden=item.height_overridden)
            for item in items
        ]
    _progress(progress_callback, 0, "正在查询 FAA")
    cancelled = False
    for number, index in enumerate(targets):
        if cancel_check and cancel_check():
            cancelled = True
            break
        item = items[index]
        try:
            record = fetch_faa_case(item.asn)
            if record.asn != item.asn:
                raise ValueError("FAA 返回记录的 ASN 与请求不一致")
            items[index] = replace(
                item, record=record, query_error="", screening=None, screening_error="",
                elevation_ft=item.elevation_ft if item.height_overridden else record.calculation_height_ft,
                final_result=None, final_error="",
            )
        except InterruptedError:
            cancelled = True
            break
        except Exception as exc:
            items[index] = replace(
                item, record=None, query_error=str(exc) or type(exc).__name__,
                screening=None, screening_error="", final_result=None, final_error="",
                elevation_ft=item.elevation_ft if item.height_overridden else None,
            )
        _progress(progress_callback, round((number + 1) / max(1, len(targets)) * 100),
                  f"FAA 查询 {number + 1}/{len(targets)}：{item.asn}")
    if not targets:
        _progress(progress_callback, 100, "所有编号均已查询成功")
    if cancel_check and cancel_check():
        cancelled = True
    return replace(batch, items=tuple(items), snapshot=batch.snapshot if retry_only else None,
                   cancelled=cancelled, export_selection=None)


def screen_faa_batch(
    batch: FaaBatchResult,
    databases: Sequence[NearbySearchDatabase],
    parameters: PathAreaParameters,
    *,
    eosid_routes: Sequence[StoredEosidRoute] = (),
    progress_callback: ProgressCallback | None = None,
    cancel_check: CancelCheck | None = None,
) -> FaaBatchResult:
    """Screen each fetched point using a frozen configuration; cancellation is atomic."""
    _raise_if_cancelled(cancel_check)
    snapshot = FaaBatchSnapshot(
        tuple(replace(source, path=Path(source.path), display_name=source.display_name or Path(source.path).name)
              for source in databases),
        parameters.validate(), tuple(deepcopy(eosid_routes)),
    )
    query_context = NavQueryContext()
    items = []
    for index, item in enumerate(batch.items):
        _raise_if_cancelled(cancel_check)
        query_context.validate_all()
        item = replace(item, screening=None, screening_error="", final_result=None, final_error="")
        if item.record is not None:
            try:
                result = locate_manual_point_nearby_databases(
                    snapshot.databases, item.record.latitude, item.record.longitude, snapshot.parameters,
                    original_input=item.asn, faa_case=item.record, eosid_routes=snapshot.eosid_routes,
                    cancel_check=cancel_check, query_context=query_context,
                )
                item = replace(item, screening=result)
            except (InterruptedError, NavDatabaseChangedError):
                raise
            except Exception as exc:
                item = replace(item, screening_error=str(exc) or type(exc).__name__)
        items.append(item)
        _progress(progress_callback, round((index + 1) / max(1, len(batch.items)) * 100),
                  f"初筛 {index + 1}/{len(batch.items)}：{item.asn}")
    _raise_if_cancelled(cancel_check)
    query_context.validate_all()
    return replace(batch, items=tuple(items), snapshot=snapshot, cancelled=False, export_selection=None)


def check_faa_batch(
    batch: FaaBatchResult,
    *,
    progress_callback: ProgressCallback | None = None,
    cancel_check: CancelCheck | None = None,
) -> FaaBatchResult:
    """Calculate complete hits with each ASN's height and screened source set."""
    _raise_if_cancelled(cancel_check)
    if batch.snapshot is None:
        raise ValueError("请先完成 FAA 批量保护区初筛")
    snapshot = batch.snapshot
    query_context = NavQueryContext()
    items = []
    for index, item in enumerate(batch.items):
        _raise_if_cancelled(cancel_check)
        query_context.validate_all()
        item = replace(item, final_result=None, final_error="")
        if (item.record is not None and item.screening is not None
                and item.screening.matches and item.elevation_ft is not None):
            try:
                if not math.isfinite(item.elevation_ft):
                    raise ValueError("障碍物总高必须是有效数字")
                sources = _screened_sources(snapshot.databases, item.screening)
                result = locate_manual_ft_obstacle_nearby_databases(
                    sources, item.record.latitude, item.record.longitude, item.elevation_ft, snapshot.parameters,
                    original_input=item.asn, faa_case=item.record, eosid_routes=snapshot.eosid_routes,
                    force_all_databases=True, cancel_check=cancel_check, query_context=query_context,
                )
                item = replace(item, final_result=retain_screening_diagnostics(result, item.screening))
            except (InterruptedError, NavDatabaseChangedError):
                raise
            except Exception as exc:
                item = replace(item, final_error=str(exc) or type(exc).__name__)
        items.append(item)
        _progress(progress_callback, round((index + 1) / max(1, len(batch.items)) * 100),
                  f"高度计算 {index + 1}/{len(batch.items)}：{item.asn}")
    _raise_if_cancelled(cancel_check)
    query_context.validate_all()
    return replace(batch, items=tuple(items), cancelled=False, export_selection=None)


def reset_faa_batch_screening(batch: FaaBatchResult) -> FaaBatchResult:
    """Invalidate geometry-dependent results without discarding queried FAA records."""
    return replace(
        batch, snapshot=None, export_selection=None,
        items=tuple(replace(item, screening=None, screening_error="", final_result=None, final_error="")
                    for item in batch.items),
    )


def set_faa_batch_height(batch: FaaBatchResult, asn: str, elevation_ft: float | None) -> FaaBatchResult:
    """Set one explicit height (or mark it missing), invalidating only that final result."""
    if elevation_ft is not None:
        elevation_ft = float(elevation_ft)
        if not math.isfinite(elevation_ft):
            raise ValueError("障碍物总高必须是有效数字")
    if not any(item.asn == asn for item in batch.items):
        raise ValueError(f"FAA 批次中没有编号 {asn}")
    items = tuple(
        replace(item, elevation_ft=elevation_ft, height_overridden=True, final_result=None, final_error="")
        if item.asn == asn else item
        for item in batch.items
    )
    return replace(batch, items=items, export_selection=None)


def _screened_sources(
    databases: tuple[NearbySearchDatabase, ...],
    screening: NearbyAirportHorizontalSearchResult,
) -> tuple[NearbySearchDatabase, ...]:
    """Resolve only sources recorded as successfully searched by this point."""
    sources = []
    for database_id, name in zip(screening.searched_database_ids, screening.searched_database_names):
        candidates = [
            source for source in databases
            if (source.database_id == database_id if database_id else source.display_name == name)
        ]
        if not candidates:
            raise ValueError(f"初筛导航库 {name or database_id} 不在冻结配置中，请重新初筛")
        for source in candidates:
            if not source.path.exists():
                raise ValueError(f"初筛导航库 {source.display_name} 已不可用，请重新初筛")
            if source not in sources:
                sources.append(source)
    if not sources:
        # Production screening always records IDs/names. Do not silently broaden
        # the search if a stale or externally constructed result lacks provenance.
        raise ValueError("初筛结果缺少导航库来源，请重新初筛")
    return tuple(sources)


def _progress(callback: ProgressCallback | None, percent: int, message: str) -> None:
    if callback:
        callback(percent, message)


def _raise_if_cancelled(cancel_check: CancelCheck | None) -> None:
    if cancel_check and cancel_check():
        raise InterruptedError("已取消 FAA 批量处理")

"""Filter manual obstacle final results by rows selected in the UI."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable

from runway_path_builder.services.faa_batch import FaaBatchResult
from runway_path_builder.services.obstacle_check import (
    ManualReferencePolarFtBatchResult,
    ManualReferencePolarFtPointResult,
    ManualRunwayPolarFtBatchResult,
    ManualRunwayPolarFtPointResult,
    NearbyAirportManualFtSearchResult,
)


NEARBY_MANUAL_FT_KIND = "nearby_manual_ft"
RUNWAY_POLAR_FT_KIND = "runway_polar_ft"
REFERENCE_POLAR_FT_KIND = "reference_polar_ft"
FAA_BATCH_FT_KIND = "faa_batch_ft"
MATCHES_COLLECTION = "matches"
MANUAL_REVIEWS_COLLECTION = "manual_reviews"


@dataclass(frozen=True)
class ManualResultSelectionRef:
    """A stable reference from one final-result table row back to the result object."""

    result_kind: str
    collection: str
    index: int
    point_index: int | None = None


ManualFinalResult = (
    NearbyAirportManualFtSearchResult
    | ManualRunwayPolarFtBatchResult
    | ManualReferencePolarFtBatchResult
    | FaaBatchResult
)


def filter_manual_final_result(
    result: ManualFinalResult,
    refs: Iterable[ManualResultSelectionRef],
) -> ManualFinalResult:
    """Return a copy of a final result containing only selected hits/reviews."""
    if isinstance(result, FaaBatchResult):
        return filter_faa_batch_result(result, refs)
    if isinstance(result, ManualRunwayPolarFtBatchResult):
        return filter_manual_runway_polar_ft_result(result, refs)
    if isinstance(result, ManualReferencePolarFtBatchResult):
        return filter_manual_reference_polar_ft_result(result, refs)
    return filter_manual_ft_result(result, refs)


def filter_faa_batch_result(
    result: FaaBatchResult,
    refs: Iterable[ManualResultSelectionRef],
) -> FaaBatchResult:
    """Select FAA detail rows while preserving the complete batch audit trail."""
    selected = set()
    for ref in refs:
        if (
            ref.result_kind != FAA_BATCH_FT_KIND
            or ref.point_index is None
            or not 0 <= ref.point_index < len(result.items)
            or ref.collection not in (MATCHES_COLLECTION, MANUAL_REVIEWS_COLLECTION)
        ):
            continue
        item = result.items[ref.point_index]
        if item.final_result is None:
            continue
        rows = getattr(item.final_result, ref.collection)
        if 0 <= ref.index < len(rows):
            selected.add((item.asn, ref.collection, ref.index))
    # Keep original batch ordering, independent of table sorting or click order.
    selection = tuple(
        (item.asn, collection, index)
        for item in result.items
        if item.final_result is not None
        for collection in (MATCHES_COLLECTION, MANUAL_REVIEWS_COLLECTION)
        for index in range(len(getattr(item.final_result, collection)))
        if (item.asn, collection, index) in selected
        and (
            result.export_selection is None
            or (item.asn, collection, index) in result.export_selection
        )
    )
    return replace(result, export_selection=selection)


def filter_manual_ft_result(
    result: NearbyAirportManualFtSearchResult,
    refs: Iterable[ManualResultSelectionRef],
) -> NearbyAirportManualFtSearchResult:
    """Filter a direct-coordinate final result by selected table rows."""
    matches, reviews = _selected_indexes(refs, NEARBY_MANUAL_FT_KIND, None)
    return replace(
        result,
        matches=[match for index, match in enumerate(result.matches) if index in matches],
        manual_reviews=[
            review for index, review in enumerate(result.manual_reviews) if index in reviews
        ],
    )


def filter_manual_runway_polar_ft_result(
    result: ManualRunwayPolarFtBatchResult,
    refs: Iterable[ManualResultSelectionRef],
) -> ManualRunwayPolarFtBatchResult:
    """Filter a runway-threshold polar final result by selected table rows."""
    selected_by_point: dict[int, tuple[set[int], set[int]]] = {}
    for ref in refs:
        if ref.result_kind != RUNWAY_POLAR_FT_KIND or ref.point_index is None:
            continue
        matches, reviews = selected_by_point.setdefault(ref.point_index, (set(), set()))
        if ref.collection == MATCHES_COLLECTION:
            matches.add(ref.index)
        elif ref.collection == MANUAL_REVIEWS_COLLECTION:
            reviews.add(ref.index)

    point_results: list[ManualRunwayPolarFtPointResult] = []
    for point_index, point_result in enumerate(result.point_results):
        selected = selected_by_point.get(point_index)
        if selected is None:
            continue
        matches, reviews = selected
        search = point_result.search_result
        filtered_search = replace(
            search,
            matches=[
                match for index, match in enumerate(search.matches) if index in matches
            ],
            manual_reviews=[
                review
                for index, review in enumerate(search.manual_reviews)
                if index in reviews
            ],
        )
        if filtered_search.matches or filtered_search.manual_reviews:
            point_results.append(replace(point_result, search_result=filtered_search))
    return replace(result, point_results=point_results)


def filter_manual_reference_polar_ft_result(
    result: ManualReferencePolarFtBatchResult,
    refs: Iterable[ManualResultSelectionRef],
) -> ManualReferencePolarFtBatchResult:
    """Filter a reference-point polar final result by selected table rows."""
    selected_by_point: dict[int, tuple[set[int], set[int]]] = {}
    for ref in refs:
        if ref.result_kind != REFERENCE_POLAR_FT_KIND or ref.point_index is None:
            continue
        matches, reviews = selected_by_point.setdefault(ref.point_index, (set(), set()))
        if ref.collection == MATCHES_COLLECTION:
            matches.add(ref.index)
        elif ref.collection == MANUAL_REVIEWS_COLLECTION:
            reviews.add(ref.index)

    point_results: list[ManualReferencePolarFtPointResult] = []
    for point_index, point_result in enumerate(result.point_results):
        selected = selected_by_point.get(point_index)
        if selected is None:
            continue
        matches, reviews = selected
        search = point_result.search_result
        filtered_search = replace(
            search,
            matches=[
                match for index, match in enumerate(search.matches) if index in matches
            ],
            manual_reviews=[
                review
                for index, review in enumerate(search.manual_reviews)
                if index in reviews
            ],
        )
        if filtered_search.matches or filtered_search.manual_reviews:
            point_results.append(replace(point_result, search_result=filtered_search))
    return replace(result, point_results=point_results)


def manual_final_result_row_count(result: ManualFinalResult) -> int:
    """Return the number of exportable hit/review rows in a final result."""
    if isinstance(result, (ManualRunwayPolarFtBatchResult, ManualReferencePolarFtBatchResult)):
        return len(result.matches) + len(result.manual_reviews)
    return len(result.matches) + len(result.manual_reviews)


def _selected_indexes(
    refs: Iterable[ManualResultSelectionRef],
    result_kind: str,
    point_index: int | None,
) -> tuple[set[int], set[int]]:
    matches: set[int] = set()
    reviews: set[int] = set()
    for ref in refs:
        if ref.result_kind != result_kind or ref.point_index != point_index:
            continue
        if ref.collection == MATCHES_COLLECTION:
            matches.add(ref.index)
        elif ref.collection == MANUAL_REVIEWS_COLLECTION:
            reviews.add(ref.index)
    return matches, reviews

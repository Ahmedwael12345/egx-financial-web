"""Canonical reported observations with mapping and period evidence."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType

from .account_mappings import REVIEWED_ACCOUNTS, UNRESOLVED_ACCOUNTS, CanonicalConcept
from .models import StatementType, ValueKind, ValueStatus
from .silver import SilverFinancialDataset, SilverObservation, SourcePosition


class MappingConfidence(StrEnum):
    REVIEWED = "reviewed"
    AMBIGUOUS = "ambiguous"


class PeriodBasis(StrEnum):
    STANDALONE_QUARTER = "standalone_quarter"
    POINT_IN_TIME = "point_in_time"
    UNKNOWN = "unknown"


class EvidenceConfidence(StrEnum):
    INFERRED = "inferred"
    VERIFIED = "verified"
    UNKNOWN = "unknown"


class UnitKind(StrEnum):
    MONETARY_TOTAL = "monetary_total"
    PERCENTAGE = "percentage"
    PER_SHARE = "per_share"
    SHARE_COUNT = "share_count"
    UNKNOWN = "unknown"


class MappingIssueCode(StrEnum):
    UNMAPPED_ACCOUNT = "unmapped_account"
    AMBIGUOUS_MAPPING = "ambiguous_mapping"
    DUPLICATE_CANONICAL_CANDIDATE = "duplicate_canonical_candidate"
    INCOMPATIBLE_VALUE_TYPE = "incompatible_value_type"
    INVALID_SOURCE = "invalid_source"


@dataclass(frozen=True, slots=True)
class PeriodEvidence:
    basis: PeriodBasis
    confidence: EvidenceConfidence
    evidence: str | None = None


_UNKNOWN_PERIOD = PeriodEvidence(PeriodBasis.UNKNOWN, EvidenceConfidence.UNKNOWN)
_SAMPLED_FLOW = PeriodEvidence(
    PeriodBasis.STANDALONE_QUARTER,
    EvidenceConfidence.INFERRED,
    "Phase 3B: SWDY FY2024/FY2025 quarterly-to-annual flow comparison.",
)
_SAMPLED_BALANCE = PeriodEvidence(
    PeriodBasis.POINT_IN_TIME,
    EvidenceConfidence.VERIFIED,
    "Phase 3B: SWDY FY2024/FY2025 quarter-end and annual balance comparison.",
)
_SAMPLED_PERIODS = frozenset(
    date(year, month, day)
    for year in (2024, 2025)
    for month, day in ((3, 31), (6, 30), (9, 30), (12, 31))
)
_SAMPLED_ACCOUNTS = MappingProxyType(
    {
        (StatementType.INCOME_STATEMENT, "revenue"): _SAMPLED_FLOW,
        (StatementType.INCOME_STATEMENT, "operating income"): _SAMPLED_FLOW,
        (StatementType.INCOME_STATEMENT, "net income"): _SAMPLED_FLOW,
        (StatementType.CASH_FLOW_STATEMENT, "operating cash flow"): _SAMPLED_FLOW,
        (StatementType.CASH_FLOW_STATEMENT, "capital expenditures"): _SAMPLED_FLOW,
        (StatementType.CASH_FLOW_STATEMENT, "free cash flow"): _SAMPLED_FLOW,
        (StatementType.BALANCE_SHEET, "cash & equivalents"): _SAMPLED_BALANCE,
        (StatementType.BALANCE_SHEET, "cash & short-term investments"): _SAMPLED_BALANCE,
        (StatementType.BALANCE_SHEET, "total assets"): _SAMPLED_BALANCE,
        (StatementType.BALANCE_SHEET, "total debt"): _SAMPLED_BALANCE,
    }
)


@dataclass(frozen=True, slots=True)
class GoldObservation:
    source: SilverObservation
    candidate_concept: CanonicalConcept | None
    mapping_confidence: MappingConfidence | None
    unit_kind: UnitKind
    period: PeriodEvidence

    @property
    def concept(self) -> CanonicalConcept | None:
        """Canonical identity is available only for an unambiguous reviewed mapping."""
        if self.mapping_confidence is MappingConfidence.REVIEWED:
            return self.candidate_concept
        return None

    @property
    def currency_evidence(self) -> str | None:
        """Provider page currency for monetary totals, with no row conversion."""
        if self.unit_kind is UnitKind.MONETARY_TOTAL:
            return self.source.statement.metadata.currency
        return None

    @property
    def scale_evidence(self) -> str | None:
        """Provider page scale for monetary totals, with no row conversion."""
        if self.unit_kind is UnitKind.MONETARY_TOTAL:
            return self.source.statement.metadata.scale
        return None


@dataclass(frozen=True, slots=True)
class GoldMappingIssue:
    code: MappingIssueCode
    statement_type: StatementType
    source_labels: tuple[str, ...]
    positions: tuple[SourcePosition, ...]
    candidate_concept: CanonicalConcept | None = None


@dataclass(frozen=True, slots=True)
class GoldFinancialDataset:
    silver: SilverFinancialDataset
    observations: tuple[GoldObservation, ...]
    issues: tuple[GoldMappingIssue, ...]

    @property
    def mapped(self) -> tuple[GoldObservation, ...]:
        return tuple(
            observation for observation in self.observations if observation.concept is not None
        )

    @property
    def unmapped(self) -> tuple[GoldObservation, ...]:
        return tuple(
            observation for observation in self.observations if observation.concept is None
        )

    @property
    def unmapped_labels(self) -> tuple[tuple[StatementType, str], ...]:
        return tuple(
            dict.fromkeys(
                (item.source.statement.statement_type, item.source.source_label)
                for item in self.unmapped
            )
        )

    @property
    def ambiguous_labels(self) -> tuple[tuple[StatementType, str], ...]:
        return tuple(
            dict.fromkeys(
                (item.source.statement.statement_type, item.source.source_label)
                for item in self.observations
                if item.mapping_confidence is MappingConfidence.AMBIGUOUS
            )
        )


def _period_evidence(source: SilverObservation, provider: str) -> PeriodEvidence:
    statement = source.statement.statement_type
    if (
        provider == "StockAnalysis"
        and (source.market, source.ticker) == ("EGX", "SWDY")
        and source.position.period_end in _SAMPLED_PERIODS
        and isinstance(statement, StatementType)
    ):
        path = statement.value.replace("_", "-")
        if source.statement.source_url == (
            f"https://stockanalysis.com/quote/egx/SWDY/financials/{path}/?p=quarterly"
        ):
            return _SAMPLED_ACCOUNTS.get((statement, source.normalized_label), _UNKNOWN_PERIOD)
    return _UNKNOWN_PERIOD


def _unit_kind(source: SilverObservation, candidate: CanonicalConcept | None) -> UnitKind:
    if source.measurement.kind is ValueKind.PERCENTAGE:
        return UnitKind.PERCENTAGE
    label = source.normalized_label
    if label.endswith(" per share") or label in {"eps", "eps (basic)", "eps (diluted)"}:
        return UnitKind.PER_SHARE
    if label == "shares outstanding" or label.startswith("shares outstanding ("):
        return UnitKind.SHARE_COUNT
    if candidate is not None:
        return UnitKind.MONETARY_TOTAL
    return UnitKind.UNKNOWN


def _map_observation(
    source: SilverObservation, provider: str
) -> tuple[GoldObservation, MappingIssueCode | None]:
    statement = source.statement.statement_type
    key = (statement, source.normalized_label)
    candidate = None
    reviewed = None
    if (provider, source.market) == ("StockAnalysis", "EGX") and isinstance(
        statement, StatementType
    ):
        reviewed = REVIEWED_ACCOUNTS.get(key)
        candidate = reviewed or UNRESOLVED_ACCOUNTS.get(key)

    unit = _unit_kind(source, candidate)
    period = _period_evidence(source, provider)
    observation = GoldObservation(source, candidate, None, unit, period)
    if candidate is None:
        return observation, MappingIssueCode.UNMAPPED_ACCOUNT
    measurement = source.measurement
    if unit is not UnitKind.MONETARY_TOTAL or (
        measurement.status is ValueStatus.PARSED and measurement.kind is not ValueKind.NUMBER
    ):
        return observation, MappingIssueCode.INCOMPATIBLE_VALUE_TYPE
    if (
        source.statement.error is not None
        or source.position.period_end is None
        or source.position.period_end not in source.statement.periods
        or (
            measurement.status is ValueStatus.PARSED
            and (not isinstance(measurement.value, Decimal) or not measurement.value.is_finite())
        )
    ):
        return observation, MappingIssueCode.INVALID_SOURCE
    if reviewed is None:
        return replace(
            observation, mapping_confidence=MappingConfidence.AMBIGUOUS
        ), MappingIssueCode.AMBIGUOUS_MAPPING
    return replace(observation, mapping_confidence=MappingConfidence.REVIEWED), None


def to_gold(silver: SilverFinancialDataset) -> GoldFinancialDataset:
    """Apply reviewed account mappings in memory while retaining every Silver observation."""
    observations: list[GoldObservation] = []
    label_issues = defaultdict(list)
    candidates = defaultdict(list)
    for index, source in enumerate(silver.observations):
        observation, issue = _map_observation(source, silver.provider)
        observations.append(observation)
        if issue is not None:
            key = (
                issue,
                source.statement.statement_type,
                source.source_label,
                observation.candidate_concept,
            )
            label_issues[key].append(source.position)
        if observation.mapping_confidence is not None:
            key = (
                source.market,
                source.ticker,
                observation.candidate_concept,
                source.position.period_end,
            )
            candidates[key].append(index)

    issues = [
        GoldMappingIssue(code, statement, (label,), tuple(positions), candidate)
        for (code, statement, label, candidate), positions in label_issues.items()
    ]
    for (_, _, candidate, _), indexes in candidates.items():
        if len(indexes) < 2:
            continue
        sources = [observations[index].source for index in indexes]
        issues.append(
            GoldMappingIssue(
                MappingIssueCode.DUPLICATE_CANONICAL_CANDIDATE,
                sources[0].statement.statement_type,
                tuple(dict.fromkeys(source.source_label for source in sources)),
                tuple(source.position for source in sources),
                candidate,
            )
        )
        for index in indexes:
            observations[index] = replace(
                observations[index], mapping_confidence=MappingConfidence.AMBIGUOUS
            )

    return GoldFinancialDataset(silver, tuple(observations), tuple(issues))

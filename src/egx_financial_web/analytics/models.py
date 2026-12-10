"""Immutable reported and derived financial results."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from ..etl.account_mappings import CanonicalConcept
from ..etl.gold import EvidenceConfidence, GoldFinancialDataset, GoldMappingIssue, UnitKind
from ..etl.silver import QualityIssue, SourcePosition


class Metric(StrEnum):
    DEBT_TO_ASSETS = "debt_to_assets"
    REVENUE_YOY = "revenue_yoy"
    REVENUE_QOQ = "revenue_qoq"
    OPERATING_INCOME_YOY = "operating_income_yoy"
    OPERATING_INCOME_QOQ = "operating_income_qoq"
    NET_INCOME_YOY = "net_income_yoy"
    NET_INCOME_QOQ = "net_income_qoq"
    OPERATING_MARGIN = "operating_margin"
    NET_MARGIN = "net_margin"
    FREE_CASH_FLOW = "free_cash_flow"
    FCF_MARGIN = "fcf_margin"
    OPERATING_CASH_FLOW_MARGIN = "operating_cash_flow_margin"
    TTM_REVENUE = "ttm_revenue"
    TTM_OPERATING_INCOME = "ttm_operating_income"
    TTM_NET_INCOME = "ttm_net_income"
    TTM_OPERATING_CASH_FLOW = "ttm_operating_cash_flow"
    TTM_FREE_CASH_FLOW = "ttm_free_cash_flow"


class PeriodBasis(StrEnum):
    STANDALONE_QUARTER = "standalone_quarter"
    POINT_IN_TIME = "point_in_time"
    TTM = "ttm"
    UNKNOWN = "unknown"


class Status(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"


class Reason(StrEnum):
    MISSING_INPUT = "missing_input"
    INVALID_INPUT = "invalid_input"
    AMBIGUOUS_INPUT = "ambiguous_input"
    DUPLICATE_CANDIDATE = "duplicate_candidate"
    UNKNOWN_PERIOD_BASIS = "unknown_period_basis"
    INCOMPATIBLE_PERIOD = "incompatible_period"
    INCOMPATIBLE_UNIT = "incompatible_unit"
    ZERO_DENOMINATOR = "zero_denominator"
    NONPOSITIVE_DENOMINATOR = "nonpositive_denominator"
    NONPOSITIVE_GROWTH_BASE = "nonpositive_growth_base"
    MISSING_COMPARATOR = "missing_comparator"
    NONCONSECUTIVE_PERIOD = "nonconsecutive_period"
    CAPEX_SIGN_UNVERIFIED = "capex_sign_unverified"


class WarningCode(StrEnum):
    GROWTH_SIGN_CHANGE = "growth_sign_change"
    KNOWN_ANNUAL_RECONCILIATION_DIFFERENCE = "known_annual_reconciliation_difference"


@dataclass(frozen=True, slots=True)
class Period:
    end: date
    basis: PeriodBasis
    start: date | None = None


@dataclass(frozen=True, slots=True)
class Unit:
    kind: UnitKind | Literal["ratio"]
    currency: str | None = None
    scale: str | None = None


@dataclass(frozen=True, slots=True)
class InputReference:
    """Identifies a Gold observation within the analysis's source dataset."""

    concept: CanonicalConcept
    position: SourcePosition


@dataclass(frozen=True, slots=True, kw_only=True)
class FinancialResult:
    period: Period
    unit: Unit
    value: Decimal | None = None
    reason: Reason | None = None
    confidence: EvidenceConfidence = EvidenceConfidence.UNKNOWN
    inputs: tuple[InputReference, ...] = ()
    warnings: tuple[WarningCode, ...] = ()

    @property
    def status(self) -> Status:
        return Status.AVAILABLE if self.value is not None else Status.UNAVAILABLE


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportedResult(FinancialResult):
    concept: CanonicalConcept


@dataclass(frozen=True, slots=True, kw_only=True)
class MetricResult(FinancialResult):
    metric: Metric
    definition_version: str = "1"


@dataclass(frozen=True, slots=True)
class CompanyAnalysis:
    gold: GoldFinancialDataset
    reporting_dates: tuple[date, ...]
    reported: tuple[ReportedResult, ...]
    metrics: tuple[MetricResult, ...]

    @property
    def market(self) -> str:
        return self.gold.silver.market

    @property
    def ticker(self) -> str:
        return self.gold.silver.ticker

    @property
    def quality_issues(self) -> tuple[QualityIssue | GoldMappingIssue, ...]:
        return (*self.gold.silver.issues, *self.gold.issues)

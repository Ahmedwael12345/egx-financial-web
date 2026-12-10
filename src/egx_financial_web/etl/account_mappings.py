"""Reviewed EGX StockAnalysis selectors. Unresolved selectors are kept separately."""

from enum import StrEnum
from types import MappingProxyType

from .models import StatementType


class CanonicalConcept(StrEnum):
    REVENUE = "revenue"
    COST_OF_REVENUE = "cost_of_revenue"
    GROSS_PROFIT = "gross_profit"
    SELLING_GENERAL_ADMIN = "selling_general_admin"
    OPERATING_EXPENSES = "operating_expenses"
    OPERATING_INCOME = "operating_income"
    INTEREST_EXPENSE = "interest_expense"
    PRETAX_INCOME = "pretax_income"
    INCOME_TAX_EXPENSE = "income_tax_expense"
    NET_INCOME = "net_income"
    DEPRECIATION_AMORTIZATION = "depreciation_amortization"
    CASH_AND_EQUIVALENTS = "cash_and_equivalents"
    CASH_AND_SHORT_TERM_INVESTMENTS = "cash_and_short_term_investments"
    SHORT_TERM_INVESTMENTS = "short_term_investments"
    RECEIVABLES = "receivables"
    INVENTORY = "inventory"
    TOTAL_CURRENT_ASSETS = "total_current_assets"
    PROPERTY_PLANT_EQUIPMENT = "property_plant_equipment"
    TOTAL_ASSETS = "total_assets"
    ACCOUNTS_PAYABLE = "accounts_payable"
    SHORT_TERM_DEBT = "short_term_debt"
    LONG_TERM_DEBT = "long_term_debt"
    TOTAL_DEBT = "total_debt"
    TOTAL_CURRENT_LIABILITIES = "total_current_liabilities"
    TOTAL_LIABILITIES = "total_liabilities"
    SHAREHOLDERS_EQUITY = "shareholders_equity"
    TOTAL_LIABILITIES_AND_EQUITY = "total_liabilities_and_equity"
    OPERATING_CASH_FLOW = "operating_cash_flow"
    INVESTING_CASH_FLOW = "investing_cash_flow"
    FINANCING_CASH_FLOW = "financing_cash_flow"
    CAPITAL_EXPENDITURES = "capital_expenditures"
    COMMON_DIVIDENDS_PAID = "common_dividends_paid"


_INCOME = StatementType.INCOME_STATEMENT
_BALANCE = StatementType.BALANCE_SHEET
_CASH_FLOW = StatementType.CASH_FLOW_STATEMENT
_C = CanonicalConcept

# Exact reported line items. No component addition or fallback aliases.
REVIEWED_ACCOUNTS = MappingProxyType(
    {
        (_INCOME, "revenue"): _C.REVENUE,
        (_INCOME, "cost of revenue"): _C.COST_OF_REVENUE,
        (_INCOME, "gross profit"): _C.GROSS_PROFIT,
        (_INCOME, "selling, general & admin"): _C.SELLING_GENERAL_ADMIN,
        (_INCOME, "operating expenses"): _C.OPERATING_EXPENSES,
        (_INCOME, "operating income"): _C.OPERATING_INCOME,
        (_INCOME, "interest expense"): _C.INTEREST_EXPENSE,
        (_INCOME, "pretax income"): _C.PRETAX_INCOME,
        (_INCOME, "income tax expense"): _C.INCOME_TAX_EXPENSE,
        (_INCOME, "net income"): _C.NET_INCOME,
        (_CASH_FLOW, "depreciation & amortization"): _C.DEPRECIATION_AMORTIZATION,
        (_BALANCE, "cash & equivalents"): _C.CASH_AND_EQUIVALENTS,
        (_BALANCE, "cash & short-term investments"): _C.CASH_AND_SHORT_TERM_INVESTMENTS,
        (_BALANCE, "short-term investments"): _C.SHORT_TERM_INVESTMENTS,
        (_BALANCE, "inventory"): _C.INVENTORY,
        (_BALANCE, "total current assets"): _C.TOTAL_CURRENT_ASSETS,
        (_BALANCE, "property, plant & equipment"): _C.PROPERTY_PLANT_EQUIPMENT,
        (_BALANCE, "total assets"): _C.TOTAL_ASSETS,
        (_BALANCE, "accounts payable"): _C.ACCOUNTS_PAYABLE,
        (_BALANCE, "short-term debt"): _C.SHORT_TERM_DEBT,
        (_BALANCE, "long-term debt"): _C.LONG_TERM_DEBT,
        (_BALANCE, "total debt"): _C.TOTAL_DEBT,
        (_BALANCE, "total current liabilities"): _C.TOTAL_CURRENT_LIABILITIES,
        (_BALANCE, "total liabilities"): _C.TOTAL_LIABILITIES,
        (_BALANCE, "shareholders' equity"): _C.SHAREHOLDERS_EQUITY,
        (_BALANCE, "total liabilities & equity"): _C.TOTAL_LIABILITIES_AND_EQUITY,
        (_CASH_FLOW, "operating cash flow"): _C.OPERATING_CASH_FLOW,
        (_CASH_FLOW, "investing cash flow"): _C.INVESTING_CASH_FLOW,
        (_CASH_FLOW, "financing cash flow"): _C.FINANCING_CASH_FLOW,
        (_CASH_FLOW, "capital expenditures"): _C.CAPITAL_EXPENDITURES,
        (_CASH_FLOW, "common dividends paid"): _C.COMMON_DIVIDENDS_PAID,
    }
)

UNRESOLVED_ACCOUNTS = MappingProxyType(
    {
        (_INCOME, "total revenue"): _C.REVENUE,
        (_BALANCE, "receivables"): _C.RECEIVABLES,
        (_BALANCE, "accounts receivable"): _C.RECEIVABLES,
    }
)

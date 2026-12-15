from .ap_match import APThreeWayMatch
from .cash_app import BankCashApplication
from .payroll_audit import PayrollChangeAudit
from .stock_count import InventoryCountReconcile

TASKS = {t.name: t for t in (APThreeWayMatch(), InventoryCountReconcile(), PayrollChangeAudit(), BankCashApplication())}

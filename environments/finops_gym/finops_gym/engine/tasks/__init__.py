from .ap_match import APThreeWayMatch
from .cash_app import BankCashApplication
from .payroll_audit import PayrollChangeAudit
from .stock_count import InventoryCountReconcile

_CLASSES = (APThreeWayMatch, InventoryCountReconcile, PayrollChangeAudit, BankCashApplication)
# standard size, x3 and x6: three / six times the records and trap instances (same rules, same single mid-task change)
TASKS = {t.name: t for t in [cls(scale=k) for k in (1, 3, 6) for cls in _CLASSES]}

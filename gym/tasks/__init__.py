from .ap_match import APThreeWayMatch
from .cash_app import BankCashApplication
from .payroll_audit import PayrollChangeAudit
from .stock_count import InventoryCountReconcile

_CLASSES = (APThreeWayMatch, InventoryCountReconcile, PayrollChangeAudit, BankCashApplication)
# standard size, and x3: three times the records and trap instances (same rules, same single mid-task change)
TASKS = {t.name: t for t in [cls() for cls in _CLASSES] + [cls(scale=3) for cls in _CLASSES]}

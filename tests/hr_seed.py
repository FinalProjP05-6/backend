"""seed() of migration 0017 (the synthetic HR registry), loaded from the migration file itself so the
tests use exactly the rows a deployed database gets. The data lives only in the migration (#140)."""
import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0017_hr_demo_seed.py"
_spec = importlib.util.spec_from_file_location("migration_0017_hr_demo_seed", _PATH)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

seed = _module.seed
EMPLOYEES = _module.EMPLOYEES

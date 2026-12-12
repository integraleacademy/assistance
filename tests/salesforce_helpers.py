"""Test the migration engine separately from the registered CRM year filter."""
import importlib.util
from pathlib import Path


def fresh_migration():
    spec = importlib.util.spec_from_file_location(
        "crm_test_migration", Path(__file__).parents[1] / "crm_salesforce_migration.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

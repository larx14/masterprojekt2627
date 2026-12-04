"""
Shared pytest setup.

No test may ask ERPNext for the data of the hard rules
(Governance/rule_context.py): every test starts with an empty static
source. Tests that need rule data set their own StaticSource.
"""

import pytest

from Governance import rule_context


@pytest.fixture(autouse=True)
def _no_erpnext_for_rule_data():
    old = rule_context.get_source()
    rule_context.set_source(rule_context.StaticSource())
    yield
    rule_context.set_source(old)

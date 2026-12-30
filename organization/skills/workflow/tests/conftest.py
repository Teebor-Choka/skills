"""Pytest configuration for organization core workflow tests."""


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "adversarial: negative / failure-path acceptance test (AF-01..AF-14)",
    )

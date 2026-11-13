"""Tests project skeleton configuration and imports."""

import importlib
import pytest


def test_skeleton_modules_import():
    """Verify that all core skeleton modules can be imported without errors."""
    modules = [
        "src.run_daily",
        "src.config",
        "src.sheets",
        "src.sourcing",
        "src.enrich",
        "src.scoring",
        "src.llm",
        "src.mailer",
        "src.replies",
        "src.followups",
        "src.stats",
        "src.safety",
    ]
    for mod in modules:
        imported = importlib.import_module(mod)
        assert imported.__doc__ is not None
        assert len(imported.__doc__.strip()) > 0

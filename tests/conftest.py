import pytest

from mycalburn_agents import tools


@pytest.fixture(autouse=True)
def _reset_diet_cache():
    """Garantisce isolamento tra test azzerando la cache TTL della dieta."""
    tools.invalida_cache_dieta()
    yield
    tools.invalida_cache_dieta()

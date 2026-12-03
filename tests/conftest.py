"""Tests of the Home Assistant integration (custom_components/logos) in a real Home Assistant, with the speakers and
Logos stubbed: pytest-homeassistant-custom-component (README, "Testing the integration")."""
import pytest

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield

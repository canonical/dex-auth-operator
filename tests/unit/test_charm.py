# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

import io
from unittest.mock import MagicMock, patch

import pytest
import yaml
from charmed_kubeflow_chisme.exceptions import ErrorWithStatus
from ops.model import ActiveStatus, BlockedStatus, WaitingStatus
from ops.pebble import Change, ChangeError, Task
from ops.testing import Harness

from charm import Operator

DEX_OIDC_CONFIG_RELATION = "dex-oidc-config"


@pytest.fixture
def harness():
    harness = Harness(Operator)
    harness.set_leader(True)
    harness.set_model_name("some-model")
    return harness


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
def test_log_forwarding(harness):
    with patch("charm.LogForwarder") as mock_logging:
        harness.begin()
        mock_logging.assert_called_once_with(charm=harness.charm)


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
def test_not_leader(harness):
    harness.set_leader(False)
    harness.begin_with_initial_hooks()
    assert isinstance(harness.charm.model.unit.status, WaitingStatus)
    assert (
        "status_set",
        "waiting",
        "Waiting for leadership",
        {"is_app": False},
    ) in harness._get_backend_calls()


def ensure_state(self):
    self.state.username = "test-username"
    self.state.password = "test-password"
    self.state.salt = b"$2b$12$T4A6H06j5ykPkY88iX0FMO"
    self.state.user_id = "123"


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
@patch("charm.Operator._update_layer")
def test_install_event(update, harness):
    harness.begin()
    harness.set_can_connect("dex", True)
    harness.charm.on.install.emit()
    update.assert_called()
    assert (
        "status_set",
        "maintenance",
        "Configuring dex charm",
        {"is_app": False},
    ) in harness._get_backend_calls()
    assert harness.get_container_pebble_plan("dex")._services is not None

    assert isinstance(harness.charm.model.unit.status, ActiveStatus)


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
def test_generate_dex_auth_config_raises(harness):
    """Check the method raises when static login is disabled and no connectors are provided."""
    harness.begin()
    config_updates = {
        "enable-password-db": False,
        "port": 5555,
    }

    harness.update_config(config_updates)

    with pytest.raises(ErrorWithStatus) as error:
        harness.charm._generate_dex_auth_config()
    assert (
        error.value.msg
        == "Please add a connectors configuration to proceed without a static login."
    )
    assert error.value.status_type == BlockedStatus


@pytest.mark.parametrize(
    "dex_config",
    (
        {
            "enable-password-db": False,
            "port": 5555,
            "connectors": "test-connector",
        },
        {
            "enable-password-db": True,
            "port": 5555,
            "static-username": "new-user",
            "static-password": "new-pass",
        },
    ),
)
@patch("charm.Operator._update_layer")
@patch.object(Operator, "ensure_state", ensure_state)
@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
def test_generate_dex_auth_config_returns(update_layer, dex_config, harness):
    """Check the method returns dex-auth configuration when different settings are provided."""
    harness.begin()
    harness.set_can_connect("dex", True)

    harness.update_config(dex_config)

    test_configuration = harness.charm._generate_dex_auth_config()
    assert test_configuration is not None

    test_configuration_dict = yaml.safe_load(test_configuration)
    assert (
        yaml.safe_load(harness.model.config["connectors"]) == test_configuration_dict["connectors"]
    )
    assert (
        harness.model.config["enable-password-db"] == test_configuration_dict["enablePasswordDB"]
    )

    static_passwords = test_configuration_dict.get("staticPasswords")
    assert isinstance(static_passwords, list)
    if not harness.model.config["static-username"]:
        assert len(static_passwords) == 0
    else:
        assert len(static_passwords) == 1
        assert harness.model.config["static-username"] == static_passwords[0].get("username")


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
def test_update_layer_too_many_requests_waiting_status(harness):
    """Test that _update_layer() sets the proper status if the container sends too many requests."""
    harness.begin()
    harness.set_can_connect("dex", True)

    # Mock a Task for ChangeError
    mock_task = MagicMock(spec=Task)
    mock_task.log = ["Too Many Requests in this container."]

    # Mock a Change for ChangeError
    mock_change = MagicMock(spec=Change)
    mock_change.tasks = [mock_task]

    container = harness.charm.model.unit.get_container(harness.charm._container_name)
    container.restart = MagicMock(side_effect=ChangeError("Mock ChangeError", mock_change))
    # Mock container.pull() so that we reach container.restart()
    container.pull = MagicMock(return_value=io.StringIO("old-config-value"))

    harness.charm.on.install.emit()

    assert isinstance(harness.charm.model.unit.status, WaitingStatus)
    assert "Too Many API Requests" in harness.charm.model.unit.status.message


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
@pytest.mark.parametrize(
    "status, expect_main_called",
    [
        (WaitingStatus("Too Many API Requests from container 'dex': error"), True),
        (WaitingStatus("Waiting for leadership"), False),
        (BlockedStatus("Too Many API Requests from container 'dex': error"), False),
        (ActiveStatus(), False),
    ],
)
def test_update_status_retries_only_after_too_many_requests(status, expect_main_called, harness):
    """Test that update-status re-runs main() only when stuck on a "Too Many Requests" error."""
    harness.begin()
    harness.charm.unit.status = status

    with patch.object(Operator, "main") as main:
        harness.charm.on.update_status.emit()

    assert main.called == expect_main_called


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
def test_update_layer_changeerror_raises(harness):
    """Test that _update_layer() reraises the ChangeError if there aren't too many API requests."""
    harness.begin()
    harness.set_can_connect("dex", True)

    # Mock a Task for ChangeError
    mock_task = MagicMock(spec=Task)
    mock_task.log = ["Sample log file that doesn't include a specific error."]

    # Mock a Change for ChangeError
    mock_change = MagicMock(spec=Change)
    mock_change.tasks = [mock_task]

    error_to_raise = ChangeError("Mock ChangeError", mock_change)
    container = harness.charm.model.unit.get_container(harness.charm._container_name)
    container.restart = MagicMock(side_effect=error_to_raise)
    # Mock container.pull() so that we reach container.restart()
    container.pull = MagicMock(return_value=io.StringIO("old-config-value"))

    with pytest.raises(ChangeError) as error:
        harness.charm.on.install.emit()

    # Assert that this ChangeError isn't caught by the charm code
    assert error.value is error_to_raise


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
def test_disable_static_login_no_connector_blocked_status(harness):
    harness.begin()
    harness.set_can_connect("dex", True)

    config_updates = {
        "enable-password-db": False,
        "port": 5555,
    }

    harness.update_config(config_updates)
    assert isinstance(harness.charm.model.unit.status, BlockedStatus)


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
@patch("charm.Operator._update_layer")
def test_config_changed(update, harness):
    harness.begin()

    config_updates = {
        "enable-password-db": False,
        "issuer-url": "http://my-dex.io/dex",
        "port": 5555,
        "connectors": "connector01",
        "static-username": "new-user",
        "static-password": "new-pass",
        "public-url": "",
    }

    harness.update_config(config_updates)

    update.assert_called()

    new_config = harness.model.config

    assert new_config == config_updates


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
@patch("charm.Operator._update_layer")
@patch.object(Operator, "ensure_state", ensure_state)
def test_main_oidc(update, harness):
    rel_id = harness.add_relation("oidc-client", "app")

    harness.add_relation_unit(rel_id, "app/0")
    data = {
        "id": "id",
        "name": "name",
        "redirectURIs": ["uri1"],
        "secret": "secret",
    }
    harness.update_relation_data(
        rel_id,
        "app",
        {"_supported_versions": "- v1", "data": yaml.dump(data)},
    )
    harness.begin_with_initial_hooks()
    assert isinstance(harness.charm.model.unit.status, ActiveStatus)


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
@patch("charm.Operator._update_layer")
@patch.object(Operator, "ensure_state", ensure_state)
def test_main_ingress(update, harness):
    rel_id = harness.add_relation("ingress", "app")
    harness.add_relation_unit(rel_id, "app/0")
    harness.update_relation_data(
        rel_id,
        "app",
        {"_supported_versions": "- v1"},
    )
    harness.begin_with_initial_hooks()
    assert isinstance(harness.charm.model.unit.status, ActiveStatus)

    relation_data = harness.get_relation_data(rel_id, harness.charm.app.name)
    data = {
        "prefix": "/dex",
        "rewrite": "/dex",
        "service": "dex-auth",
        "port": 5556,
    }

    assert data == yaml.safe_load(relation_data["data"])


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
def test_ambient_mesh_ingress_leader_calls_submit_config(harness):
    """Test that submit_config is called exactly once when unit is leader."""
    harness.set_leader(True)
    harness.begin()

    # Mock the submit_config method to track calls
    with patch.object(
        harness.charm.ingress_unauthenticated, "submit_config"
    ) as mock_submit_config:
        # Call the method that should trigger submit_config
        harness.charm._ambient_mesh_ingress()

        # Verify submit_config was called exactly once
        mock_submit_config.assert_called_once()


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
def test_ambient_mesh_ingress_non_leader_does_not_call_submit_config(harness):
    """Test that submit_config is never called when unit is not leader."""
    harness.set_leader(False)
    harness.begin()

    # Mock the submit_config method to track calls
    with patch.object(
        harness.charm.ingress_unauthenticated, "submit_config"
    ) as mock_submit_config:
        # Call the method that should NOT trigger submit_config
        harness.charm._ambient_mesh_ingress()

        # Verify submit_config was never called
        mock_submit_config.assert_not_called()


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
def test_dex_oidc_config_with_data(harness):
    """Test the relation data has values by default as the charm is broadcasting them."""
    harness.begin()

    rel_id = harness.add_relation(DEX_OIDC_CONFIG_RELATION, "app")
    rel_data = harness.model.get_relation(DEX_OIDC_CONFIG_RELATION, rel_id).data[harness.model.app]

    # Default values are expected
    expected_url = f"http://{harness.model.app.name}.{harness.model.name}.svc:5556/dex"
    assert rel_data["issuer-url"] == expected_url


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
def test_grpc_relation_with_data_when_data_changes(
    harness,
):
    """Test the relation data on config changed events."""
    # Change the configuration option before starting harness so
    # the correct values are passed to the DexOidcConfig lib
    # FIXME: the correct behaviour should be to change the config
    # at any point in time to trigger config events and check the
    # value gets passed correctly when it changes.
    harness.update_config({"issuer-url": "http://my-dex.io/dex"})
    harness.begin()

    # Initialise a dex-oidc-config requirer charm
    #    harness.charm.leadership_gate.get_status = MagicMock(return_value=ActiveStatus())
    #    harness.charm.kubernetes_resources.get_status = MagicMock(return_value=ActiveStatus())

    # Add relation between the requirer charm and this charm (dex-auth)
    provider_rel_id = harness.add_relation(
        relation_name=DEX_OIDC_CONFIG_RELATION, remote_app="other-app"
    )
    provider_rel_data = harness.get_relation_data(
        relation_id=provider_rel_id, app_or_unit=harness.charm.app.name
    )

    # Change the port of the service and check the value changes
    assert provider_rel_data["issuer-url"] == harness.model.config["issuer-url"]


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
@pytest.mark.parametrize(
    "issuer_url_config, default_value, expected_result",
    (
        (None, True, None),
        ("http://my-dex.io:5557/dex", False, "http://my-dex.io:5557/dex"),
    ),
)
def test_issuer_url_property_with_issuer_url_config(
    issuer_url_config, default_value, expected_result, harness
):
    """Test the property returns as expected.


    The first case assumes the issuer-url config option is not set, thus the default-value
    of "http://dex-auth.<namespace>.svc:5556/dex" should be returned; the second case should return
    the value set in the config option.
    """
    harness.update_config({"issuer-url": issuer_url_config})
    harness.begin()

    if default_value:
        expected_result = f"http://{harness.model.app.name}.{harness.model.name}.svc:5556/dex"
    assert harness.charm._issuer_url == expected_result


@patch("charm.KubernetesServicePatch", lambda *_, **__: None)
@pytest.mark.parametrize(
    "public_url_config, expected_result",
    (
        ("http://my-dex.io:5557", "http://my-dex.io:5557/dex"),
        ("my-dex.io:5557", "http://my-dex.io:5557/dex"),
    ),
)
def test_issuer_url_property_with_public_url_config(public_url_config, expected_result, harness):
    """Test the property returns as expected."""
    harness.update_config({"public-url": public_url_config})
    harness.begin()
    assert harness.charm._issuer_url == expected_result

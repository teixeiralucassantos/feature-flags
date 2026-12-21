"""The client: never raising, overrides, snapshots, reloads."""

import threading

import pytest

from feature_flags import FlagClient, FlagSetError, load_flags

DEFINITIONS = {
    "checkout": {
        "default": False,
        "rules": [
            {
                "name": "staff",
                "conditions": [
                    {"attribute": "role", "operator": "equals", "value": "staff"}
                ],
                "value": True,
            },
            {
                "name": "ramp",
                "conditions": [
                    {"attribute": "country", "operator": "in", "value": ["br"]}
                ],
                "percentage": 50,
            },
        ],
    },
    "theme": {"default": "light"},
}


@pytest.fixture
def client():
    return FlagClient(DEFINITIONS)


class TestEvaluation:
    def test_keyword_attributes_are_the_context(self, client):
        assert client.is_enabled("checkout", role="staff")

    def test_a_mapping_context_works_too(self, client):
        assert client.is_enabled("checkout", {"role": "staff"})

    def test_keywords_win_over_the_mapping(self, client):
        assert client.is_enabled("checkout", {"role": "user"}, role="staff")

    def test_an_unknown_flag_never_raises(self, client):
        decision = client.evaluate("not-a-flag")
        assert decision.value is False
        assert decision.reason == "no such flag"

    def test_the_unknown_default_is_configurable(self):
        client = FlagClient(DEFINITIONS, unknown_default="unset")
        assert client.value_of("nope") == "unset"

    def test_value_of_takes_a_per_call_fallback(self, client):
        assert client.value_of("nope", fallback="x") == "x"

    def test_a_per_call_fallback_does_not_mask_a_real_value(self, client):
        assert client.value_of("theme", fallback="x") == "light"

    def test_variant_of_returns_none_without_variants(self, client):
        assert client.variant_of("checkout", role="staff") is None

    def test_an_empty_client_answers_everything_with_the_default(self):
        assert FlagClient().is_enabled("anything") is False


class TestBaseContext:
    def test_base_attributes_apply_to_every_call(self):
        client = FlagClient(DEFINITIONS, context={"role": "staff"})
        assert client.is_enabled("checkout")

    def test_a_call_may_override_a_base_attribute(self):
        client = FlagClient(DEFINITIONS, context={"role": "staff"})
        assert not client.is_enabled("checkout", role="user", country="us")

    def test_base_context_can_be_extended(self, client):
        client.set_base_context(role="staff")
        assert client.is_enabled("checkout")


class TestOverrides:
    def test_an_override_wins_over_every_rule(self, client):
        client.override("checkout", True)
        assert client.is_enabled("checkout", role="user", country="us")

    def test_an_override_reports_itself(self, client):
        client.override("checkout", True, note="incident 42")
        decision = client.evaluate("checkout")
        assert decision.reason == "overridden: incident 42"
        assert not decision.default

    def test_an_override_can_target_one_subject(self, client):
        client.override("checkout", True, subject="u1")
        assert client.is_enabled("checkout", user_id="u1")
        assert not client.is_enabled("checkout", user_id="u2")

    def test_a_subject_override_uses_the_flag_subject_attribute(self):
        client = FlagClient(
            {"f": {"default": False, "subject_attribute": "account_id"}}
        )
        client.override("f", True, subject="a1")
        assert client.is_enabled("f", account_id="a1")
        assert not client.is_enabled("f", account_id="a2")

    def test_an_override_on_an_unknown_flag_still_applies(self, client):
        """So a flag can be forced before its definition is deployed."""
        client.override("future", "on")
        assert client.value_of("future") == "on"

    def test_a_subject_override_on_an_unknown_flag_cannot_target(self, client):
        client.override("future", "on", subject="u1")
        assert client.value_of("future") is False

    def test_clearing_an_override_restores_the_rules(self, client):
        client.override("checkout", True)
        assert client.clear_override("checkout")
        assert not client.is_enabled("checkout", country="us")

    def test_clearing_an_absent_override_reports_false(self, client):
        assert not client.clear_override("checkout")

    def test_clear_overrides_removes_all(self, client):
        client.override("checkout", True)
        client.override("theme", "dark")
        client.clear_overrides()
        assert client.overrides() == {}

    def test_overrides_survive_a_flag_reload(self, client):
        """Reloading configuration must not silently discard a pinned flag."""
        client.override("checkout", True, note="incident")
        client.replace_flags({"checkout": {"default": False}})
        assert client.is_enabled("checkout")

    def test_the_override_map_is_a_copy(self, client):
        client.override("checkout", True)
        client.overrides().clear()
        assert "checkout" in client.overrides()


class TestReloading:
    def test_a_valid_reload_takes_effect(self, client):
        client.replace_flags({"theme": {"default": "dark"}})
        assert client.value_of("theme") == "dark"

    def test_a_bad_reload_leaves_the_old_set_serving(self, client):
        """Validation happens before the swap, not after."""
        with pytest.raises(FlagSetError):
            client.replace_flags({"theme": {"defualt": "dark"}})
        assert client.value_of("theme") == "light"

    def test_a_prebuilt_flag_set_is_accepted(self, client):
        client.replace_flags(load_flags({"theme": {"default": "dark"}}))
        assert client.value_of("theme") == "dark"


class TestBulkEvaluation:
    def test_evaluate_all_covers_every_flag(self, client):
        decisions = client.evaluate_all(role="staff")
        assert set(decisions) == {"checkout", "theme"}
        assert decisions["checkout"].value is True

    def test_snapshot_is_key_to_value(self, client):
        assert client.snapshot(role="staff") == {"checkout": True, "theme": "light"}

    def test_snapshot_includes_overrides(self, client):
        client.override("theme", "dark")
        assert client.snapshot()["theme"] == "dark"

    def test_explain_all_names_every_reason(self, client):
        text = client.explain_all(role="staff")
        assert "staff" in text and "theme" in text

    def test_explain_all_handles_an_empty_set(self):
        assert FlagClient().explain_all() == "no flags defined"

    def test_evaluate_all_uses_one_context_for_every_flag(self, client):
        """A bootstrap payload must be consistent across its flags."""
        first = client.snapshot(user_id="u1", country="br")
        assert first == client.snapshot(user_id="u1", country="br")


class TestConcurrency:
    def test_reloading_while_evaluating_never_yields_a_torn_read(self):
        """A bootstrap payload must come from one version of the configuration.

        This caught a real bug: ``evaluate_all`` re-read the flag set for
        every key, so a reload between two flags produced a snapshot mixing
        the old value of one with the new value of another.
        """
        client = FlagClient({"a": {"default": 1}, "b": {"default": 1}})
        seen: list[dict] = []
        stop = threading.Event()

        def reader():
            while not stop.is_set():
                seen.append(client.snapshot())

        def writer():
            for value in range(2, 60):
                client.replace_flags(
                    {"a": {"default": value}, "b": {"default": value}}
                )

        thread = threading.Thread(target=reader)
        thread.start()
        writer()
        stop.set()
        thread.join()

        assert seen
        for snapshot in seen:
            assert snapshot["a"] == snapshot["b"], snapshot

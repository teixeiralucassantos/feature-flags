"""Loading flag sets, and reporting every problem at once."""

import json

import pytest

from feature_flags import FlagSet, FlagSetError, load_flag_file, load_flags

DEFINITIONS = {
    "checkout": {
        "default": False,
        "description": "new checkout",
        "rules": [
            {
                "name": "staff",
                "conditions": [{"attribute": "role", "operator": "equals", "value": "staff"}],
                "value": True,
            }
        ],
    },
    "theme": {
        "default": "light",
        "rules": [{"name": "split", "variants": [{"name": "dark", "weight": 1}]}],
    },
}


class TestLoading:
    def test_every_flag_is_built(self):
        flags = load_flags(DEFINITIONS)
        assert len(flags) == 2
        assert flags.keys() == ["checkout", "theme"]

    def test_lookup_and_membership(self):
        flags = load_flags(DEFINITIONS)
        assert flags["checkout"].default is False
        assert "checkout" in flags
        assert "missing" not in flags
        assert flags.get("missing") is None

    def test_iteration_yields_flags(self):
        assert {flag.key for flag in load_flags(DEFINITIONS)} == {"checkout", "theme"}

    def test_an_empty_set_is_allowed(self):
        assert len(load_flags({})) == 0

    def test_describe_covers_every_flag(self):
        text = load_flags(DEFINITIONS).describe()
        assert "checkout" in text and "theme" in text

    def test_round_trip_through_to_dict(self):
        flags = load_flags(DEFINITIONS)
        assert load_flags(flags.to_dict()).keys() == flags.keys()


class TestProblemReporting:
    def test_every_problem_is_reported_together(self):
        """Not the first one: the person fixing the file wants the list."""
        with pytest.raises(FlagSetError) as info:
            load_flags(
                {
                    "a": {"defualt": True},
                    "b": {"rules": [{"name": "r", "percent": 1}]},
                    "c": {"rules": [{"conditions": [{"attribute": "x"}]}]},
                }
            )
        assert len(info.value.problems) == 3
        text = str(info.value)
        assert "3 problems" in text
        assert "defualt" in text and "percent" in text and "'operator'" in text

    def test_a_single_problem_is_singular(self):
        with pytest.raises(FlagSetError, match="1 problem in"):
            load_flags({"a": {"defualt": True}})

    def test_a_non_mapping_root_is_rejected(self):
        with pytest.raises(FlagSetError, match="must be a mapping"):
            load_flags([{"key": "a"}])

    def test_a_non_mapping_flag_is_reported_not_raised(self):
        with pytest.raises(FlagSetError) as info:
            load_flags({"a": "yes", "b": {}})
        assert len(info.value.problems) == 1


class TestFiles:
    def test_a_file_loads(self, tmp_path):
        path = tmp_path / "flags.json"
        path.write_text(json.dumps(DEFINITIONS), encoding="utf-8")
        assert len(load_flag_file(path)) == 2

    def test_a_flags_key_is_unwrapped(self, tmp_path):
        """So a file can carry metadata without every key being a flag."""
        path = tmp_path / "flags.json"
        path.write_text(
            json.dumps({"version": 3, "flags": DEFINITIONS}), encoding="utf-8"
        )
        flags = load_flag_file(path)
        assert flags.keys() == ["checkout", "theme"]

    def test_a_missing_file_says_so(self, tmp_path):
        with pytest.raises(FlagSetError, match="no such flag file"):
            load_flag_file(tmp_path / "absent.json")

    def test_invalid_json_reports_the_line(self, tmp_path):
        path = tmp_path / "flags.json"
        path.write_text('{\n  "a": {,\n}', encoding="utf-8")
        with pytest.raises(FlagSetError, match="line 2"):
            load_flag_file(path)

    def test_file_problems_are_prefixed_with_the_path(self, tmp_path):
        path = tmp_path / "flags.json"
        path.write_text(json.dumps({"a": {"defualt": 1}}), encoding="utf-8")
        with pytest.raises(FlagSetError) as info:
            load_flag_file(path)
        assert "flags.json" in info.value.problems[0]

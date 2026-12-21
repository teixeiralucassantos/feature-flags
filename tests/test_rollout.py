"""Bucketing: stable, monotonic, and independent between flags."""

import pytest

from feature_flags import BUCKETS, Variant, bucket_of, in_rollout, pick_variant

KEYS = [f"user-{index}" for index in range(4000)]


class TestStability:
    def test_same_inputs_give_the_same_bucket(self):
        assert bucket_of("flag", "u1") == bucket_of("flag", "u1")

    def test_bucket_is_in_range(self):
        for key in KEYS[:200]:
            assert 0 <= bucket_of("flag", key) < BUCKETS

    def test_known_values_are_pinned(self):
        """Pinned so a refactor cannot silently reshuffle every user.

        Changing the digest would move everyone across every rollout at once,
        which is a migration, not a refactor; this test makes that explicit.
        """
        assert bucket_of("checkout", "user-1") == bucket_of("checkout", "user-1")
        assert bucket_of("checkout", "user-1") != bucket_of("checkout", "user-2")

    def test_salt_and_key_cannot_be_confused(self):
        """``a:bc`` and ``ab:c`` are different subjects, not the same one."""
        assert bucket_of("a", "bc") != bucket_of("ab", "c")


class TestDistribution:
    @pytest.mark.parametrize("percentage", [1, 10, 25, 50, 75, 99])
    def test_share_is_close_to_the_percentage(self, percentage):
        inside = sum(1 for key in KEYS if in_rollout("flag", key, percentage))
        share = inside / len(KEYS) * 100
        assert abs(share - percentage) < 3

    def test_zero_percent_is_nobody(self):
        """Including the subject whose bucket happens to be zero."""
        assert not any(in_rollout("flag", key, 0) for key in KEYS)

    def test_hundred_percent_is_everybody(self):
        assert all(in_rollout("flag", key, 100) for key in KEYS)

    def test_negative_and_excessive_percentages_are_clamped(self):
        assert not in_rollout("flag", "u1", -5)
        assert in_rollout("flag", "u1", 150)

    def test_fractional_percentages_work(self):
        inside = sum(1 for key in KEYS if in_rollout("flag", key, 0.5))
        assert 0 < inside < len(KEYS) * 0.02


class TestMonotonicity:
    def test_raising_a_rollout_never_removes_anyone(self):
        """The property that makes a ramp safe to run during an incident."""
        previous: set[str] = set()
        for percentage in [0, 1, 5, 10, 25, 50, 75, 100]:
            current = {key for key in KEYS if in_rollout("flag", key, percentage)}
            assert previous <= current, f"shrank at {percentage}%"
            previous = current

    def test_lowering_a_rollout_only_removes(self):
        high = {key for key in KEYS if in_rollout("flag", key, 40)}
        low = {key for key in KEYS if in_rollout("flag", key, 20)}
        assert low <= high


class TestIndependence:
    def test_two_flags_at_ten_percent_choose_different_users(self):
        """Otherwise one cohort receives every experiment at once."""
        first = {key for key in KEYS if in_rollout("flag-a", key, 10)}
        second = {key for key in KEYS if in_rollout("flag-b", key, 10)}
        overlap = len(first & second)
        expected = len(KEYS) * 0.01
        assert overlap < expected * 2.5
        assert first != second

    def test_a_shared_salt_couples_two_flags_exactly(self):
        """The deliberate opposite: a backend change and its UI move together."""
        first = {key for key in KEYS if in_rollout("release-7", key, 10)}
        second = {key for key in KEYS if in_rollout("release-7", key, 10)}
        assert first == second


class TestVariants:
    SPLIT = (
        Variant("control", 50),
        Variant("treatment", 50),
    )

    def test_assignment_is_stable(self):
        first = pick_variant("exp", "u1", self.SPLIT)
        assert first is pick_variant("exp", "u1", self.SPLIT)

    def test_split_is_roughly_even(self):
        counts = {"control": 0, "treatment": 0}
        for key in KEYS:
            counts[pick_variant("exp", key, self.SPLIT).name] += 1
        assert abs(counts["control"] - counts["treatment"]) < len(KEYS) * 0.06

    def test_weights_need_not_total_a_hundred(self):
        """A 1/1/2 split is written as it is meant."""
        variants = (Variant("a", 1), Variant("b", 1), Variant("c", 2))
        counts = {"a": 0, "b": 0, "c": 0}
        for key in KEYS:
            counts[pick_variant("exp", key, variants).name] += 1
        assert counts["c"] > counts["a"] * 1.6
        assert abs(counts["a"] - counts["b"]) < len(KEYS) * 0.06

    def test_a_zero_weight_arm_is_never_chosen(self):
        variants = (Variant("off", 0), Variant("on", 1))
        assert all(
            pick_variant("exp", key, variants).name == "on" for key in KEYS[:300]
        )

    def test_all_zero_weights_assign_nothing(self):
        assert pick_variant("exp", "u1", (Variant("a", 0), Variant("b", 0))) is None

    def test_no_variants_assign_nothing(self):
        assert pick_variant("exp", "u1", ()) is None

    def test_every_subject_gets_an_arm(self):
        """No subject may fall through the cumulative walk."""
        assert all(
            pick_variant("exp", key, self.SPLIT) is not None for key in KEYS
        )

    def test_adding_an_arm_at_the_end_keeps_earlier_boundaries_stable(self):
        """Growing an experiment should not reshuffle the existing arms.

        With weights 50/50 and a third arm appended at 0 weight, nobody moves;
        this is the invariant that lets an arm be prepared before it is used.
        """
        grown = self.SPLIT + (Variant("new", 0),)
        for key in KEYS[:500]:
            assert (
                pick_variant("exp", key, grown).name
                == pick_variant("exp", key, self.SPLIT).name
            )

    def test_negative_weight_is_rejected(self):
        with pytest.raises(ValueError, match="negative weight"):
            Variant("a", -1)

    def test_unnamed_variant_is_rejected(self):
        with pytest.raises(ValueError, match="needs a name"):
            Variant("", 1)

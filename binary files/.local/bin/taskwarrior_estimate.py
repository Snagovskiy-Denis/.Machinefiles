#!/usr/bin/env python3
"""Sum the 'estimate' UDA (ISO-8601 duration) over tasks matching a filter.

Usage: taskwarrior_estimate.py [task filter args...]
Example: taskwarrior_estimate.py project:work +PENDING
"""

import io
import re
import sys
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

try:
    from tasklib import TaskWarrior
    from tasklib.backends import TaskWarriorException

    import_error = None
except Exception as e:
    TaskWarriorException = Exception
    TaskWarrior = Mock()
    import_error = e

ISO8601_DURATION_RE = re.compile(
    r"^P"
    r"(?:(?P<years>\d+(?:\.\d+)?)Y)?"
    r"(?:(?P<months>\d+(?:\.\d+)?)M)?"
    r"(?:(?P<weeks>\d+(?:\.\d+)?)W)?"
    r"(?:(?P<days>\d+(?:\.\d+)?)D)?"
    r"(?:T"
    r"(?:(?P<hours>\d+(?:\.\d+)?)H)?"
    r"(?:(?P<minutes>\d+(?:\.\d+)?)M)?"
    r"(?:(?P<seconds>\d+(?:\.\d+)?)S)?"
    r")?$"
)


LEGACY_UNIT_DAYS = {
    "s": 1 / 86400, "sec": 1 / 86400, "secs": 1 / 86400, "second": 1 / 86400, "seconds": 1 / 86400,
    "min": 1 / 1440, "mins": 1 / 1440, "minute": 1 / 1440, "minutes": 1 / 1440,
    "h": 1 / 24, "hr": 1 / 24, "hrs": 1 / 24, "hour": 1 / 24, "hours": 1 / 24,
    "d": 1, "day": 1, "days": 1,
    "w": 7, "wk": 7, "wks": 7, "week": 7, "weeks": 7,
    "mo": 30, "mth": 30, "mths": 30, "month": 30, "months": 30,
    "q": 91, "quarter": 91, "quarters": 91,
    "y": 365, "yr": 365, "yrs": 365, "year": 365, "years": 365,
}

LEGACY_NAMED_DAYS = {
    "daily": 1, "weekly": 7, "biweekly": 14, "fortnight": 14, "sennight": 7,
    "monthly": 30, "bimonthly": 61, "quarterly": 91, "semiannual": 182,
    "annual": 365, "yearly": 365, "biannual": 730, "biennial": 730,
}

LEGACY_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([a-zA-Z]+)$")


def parse_legacy_duration(value: str) -> timedelta:
    named = LEGACY_NAMED_DAYS.get(value.lower())
    if named is not None:
        return timedelta(days=named)

    match = LEGACY_DURATION_RE.match(value)
    if match:
        amount, unit = match.groups()
        unit_days = LEGACY_UNIT_DAYS.get(unit.lower())
        if unit_days is not None:
            return timedelta(days=float(amount) * unit_days)

    raise ValueError(f"Unparsable duration: {value!r}")


def parse_duration(value: str) -> timedelta:
    if value.startswith("P"):
        match = ISO8601_DURATION_RE.match(value)
        if match and any(match.groups()):
            parts = {k: float(v) for k, v in match.groupdict().items() if v is not None}
            return timedelta(
                days=parts.get("years", 0) * 365 + parts.get("months", 0) * 30 + parts.get("days", 0),
                weeks=parts.get("weeks", 0),
                hours=parts.get("hours", 0),
                minutes=parts.get("minutes", 0),
                seconds=parts.get("seconds", 0),
            )

    return parse_legacy_duration(value)


def format_timedelta(td: timedelta) -> str:
    total_minutes = int(td.total_seconds() // 60)
    hours, minutes = divmod(total_minutes, 60)
    days, hours = divmod(hours, 24)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def get_tw_context_filter(tw: "TaskWarrior") -> str | None:
    """Make tasklib respect current context"""
    context = tw.config.get("context")
    return context and tw.config.get(f"context.{context}.read")


def main() -> int:
    if import_error:
        print(f"import: {import_error}", file=sys.stderr)
        return 1

    filter_args = sys.argv[1:]
    tw = TaskWarrior(create=False)

    if context_filter := get_tw_context_filter(tw):
        # Parenthesize: the context filter may contain a bare "or", which
        # would otherwise bind more loosely than the AND against filter_args,
        # matching tasks the context filter alone wouldn't (e.g. status
        # constraints on one side only).
        filter_args = ["(", context_filter, ")", *filter_args]

    try:
        tasks = tw.tasks.filter(*filter_args)
    except TaskWarriorException as e:
        print(f"filter failed: {e}", file=sys.stderr)
        return 1

    total = timedelta()
    matched = 0
    estimated = 0
    skipped = []

    for task in tasks:
        matched += 1
        raw = task["estimate"]
        if raw is None:
            continue
        try:
            total += parse_duration(raw)
            estimated += 1
        except ValueError as e:
            skipped.append((task["id"], task["description"], str(e)))

    print(f"Tasks matched:   {matched}")
    print(f"Tasks estimated: {estimated}")
    print(f"Total estimate:  {format_timedelta(total)}")

    if skipped:
        print(f"\nSkipped {len(skipped)} task(s) with unparsable estimate:", file=sys.stderr)
        for task_id, description, error in skipped:
            print(f"  [{task_id}] {description}: {error}", file=sys.stderr)

    return 0


class ParseDurationTests(unittest.TestCase):
    def test_iso8601_minutes(self):
        self.assertEqual(parse_duration("PT15M"), timedelta(minutes=15))

    def test_iso8601_hours_and_minutes(self):
        self.assertEqual(parse_duration("PT1H30M"), timedelta(hours=1, minutes=30))

    def test_iso8601_days(self):
        self.assertEqual(parse_duration("P1D"), timedelta(days=1))

    def test_iso8601_weeks(self):
        self.assertEqual(parse_duration("P2W"), timedelta(weeks=2))

    def test_iso8601_years_and_months(self):
        self.assertEqual(parse_duration("P1Y2M"), timedelta(days=365 + 60))

    def test_legacy_numeric_days(self):
        self.assertEqual(parse_duration("1day"), timedelta(days=1))

    def test_legacy_numeric_hours(self):
        self.assertEqual(parse_duration("4h"), timedelta(hours=4))

    def test_legacy_named_weekly(self):
        self.assertEqual(parse_duration("weekly"), timedelta(days=7))

    def test_bare_p_raises(self):
        with self.assertRaises(ValueError):
            parse_duration("P")

    def test_garbage_raises(self):
        with self.assertRaises(ValueError):
            parse_duration("not-a-duration")


class FormatTimedeltaTests(unittest.TestCase):
    def test_minutes_only(self):
        self.assertEqual(format_timedelta(timedelta(minutes=5)), "5m")

    def test_hours_and_minutes(self):
        self.assertEqual(format_timedelta(timedelta(hours=2, minutes=30)), "2h 30m")

    def test_days_and_hours(self):
        self.assertEqual(format_timedelta(timedelta(days=1, hours=3)), "1d 3h")

    def test_zero(self):
        self.assertEqual(format_timedelta(timedelta()), "0m")


class GetTwContextFilterTests(unittest.TestCase):
    def test_no_context_configured(self):
        tw = Mock()
        tw.config.get.return_value = None

        self.assertIsNone(get_tw_context_filter(tw))

    def test_context_configured_returns_read_filter(self):
        tw = Mock()
        tw.config.get.side_effect = lambda key: {
            "context": "work",
            "context.work.read": "project:work",
        }.get(key)

        self.assertEqual(get_tw_context_filter(tw), "project:work")


class MainTests(unittest.TestCase):
    @staticmethod
    def _task(id, description, estimate):
        return {"id": id, "description": description, "estimate": estimate}

    @patch(f"{__name__}.TaskWarrior")
    def test_sums_estimates_and_passes_filter_args(self, mock_tw_cls):
        tasks = [
            self._task(1, "a", "PT30M"),
            self._task(2, "b", "1h"),
            self._task(3, "c", None),
        ]
        mock_tw = Mock()
        mock_tw.config.get.return_value = None  # no context configured
        mock_tw.tasks.filter.return_value = tasks
        mock_tw_cls.return_value = mock_tw

        with (
            patch.object(sys, "argv", ["prog", "status:pending"]),
            patch("sys.stdout", new_callable=io.StringIO) as out
        ):
            rc = main()

        self.assertEqual(rc, 0)
        mock_tw.tasks.filter.assert_called_once_with("status:pending")
        self.assertIn("Tasks matched:   3", out.getvalue())
        self.assertIn("Tasks estimated: 2", out.getvalue())
        self.assertIn("1h 30m", out.getvalue())

    @patch(f"{__name__}.TaskWarrior")
    def test_applies_context_filter_before_user_filter(self, mock_tw_cls):
        mock_tw = Mock()
        mock_tw.config.get.side_effect = lambda key: {
            "context": "work",
            "context.work.read": "project:work",
        }.get(key)
        mock_tw.tasks.filter.return_value = [self._task(1, "a", "PT30M")]
        mock_tw_cls.return_value = mock_tw

        with patch.object(sys, "argv", ["prog", "status:pending"]), \
             patch("sys.stdout", new_callable=io.StringIO):
            rc = main()

        self.assertEqual(rc, 0)
        mock_tw.tasks.filter.assert_called_once_with(
            "(", "project:work", ")", "status:pending"
        )

    @patch(f"{__name__}.TaskWarrior")
    def test_parenthesizes_context_filter_containing_or(self, mock_tw_cls):
        # A bare "or" in the context filter must not bind more loosely than
        # the AND against filter_args, or it'll match tasks the context
        # filter alone wouldn't (e.g. status constraints on one side only).
        mock_tw = Mock()
        mock_tw.config.get.side_effect = lambda key: {
            "context": "w",
            "context.w.read": "scheduled < 1week or due < 1week",
        }.get(key)
        mock_tw.tasks.filter.return_value = []
        mock_tw_cls.return_value = mock_tw

        with patch.object(sys, "argv", ["prog", "status:pending"]), \
             patch("sys.stdout", new_callable=io.StringIO):
            main()

        mock_tw.tasks.filter.assert_called_once_with(
            "(", "scheduled < 1week or due < 1week", ")", "status:pending"
        )

    @patch(f"{__name__}.TaskWarrior")
    def test_skips_unparsable_estimate(self, mock_tw_cls):
        mock_tw = Mock()
        mock_tw.config.get.return_value = None
        mock_tw.tasks.filter.return_value = [self._task(1, "a", "garbage")]
        mock_tw_cls.return_value = mock_tw

        with patch.object(sys, "argv", ["prog"]), \
             patch("sys.stdout", new_callable=io.StringIO), \
             patch("sys.stderr", new_callable=io.StringIO) as err:
            rc = main()

        self.assertEqual(rc, 0)
        self.assertIn("Skipped 1 task", err.getvalue())

    @patch(f"{__name__}.TaskWarrior")
    def test_filter_failure_returns_error(self, mock_tw_cls):
        mock_tw = Mock()
        mock_tw.config.get.return_value = None
        mock_tw.tasks.filter.side_effect = TaskWarriorException("boom")
        mock_tw_cls.return_value = mock_tw

        with patch.object(sys, "argv", ["prog"]), \
             patch("sys.stderr", new_callable=io.StringIO) as err:
            rc = main()

        self.assertEqual(rc, 1)
        self.assertIn("filter failed: boom", err.getvalue())


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        sys.argv.pop(1)
        unittest.main()
    else:
        sys.exit(main())

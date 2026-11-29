"""Where the look-back's `completed` leaves each due item."""

from __future__ import annotations

from datetime import date

import pytest

from pantaray_agents.agents.memory_agent.agent import judge_outcome_statuses
from pantaray_agents.conversation.loop import Continue, Finish
from pantaray_agents.local_runtime.runtime.help_outcomes import (
    DueOutcome,
    OutcomeStatus,
)
from pantaray_agents.schema.agent.base import JSONValue

TODAY = date(2026, 3, 1)
DUE = tuple(
    DueOutcome(
        kind=kind,
        item_id=item_id,
        delivered_at="2026-02-01T00:00:00.000Z",
        expectation="",
        source_suggestion_id=None,
        expected_by=None,
    )
    for kind, item_id in (("suggestion", "s-1"), ("action", "a-1"))
)
SETTLED: JSONValue = {"item_id": "s-1", "status": "settled", "expected_by": None}


def _open(item_id: str, expected_by: JSONValue) -> JSONValue:
    return {"item_id": item_id, "status": "open", "expected_by": expected_by}


@pytest.mark.usefixtures("tokyo_local_zone")
def test_each_item_is_settled_or_open_until_the_end_of_its_local_day() -> None:
    judged = judge_outcome_statuses(
        # Recorded twice, the later entry stands.
        {"outcomes": [_open("s-1", "2026-03-09"), _open("a-1", "2026-03-01"), SETTLED]},
        due=DUE,
        today=TODAY,
    )

    assert judged == Finish(
        (
            OutcomeStatus(kind="suggestion", item_id="s-1", expected_by=None),
            # Today is accepted: its end is still ahead of this run.
            OutcomeStatus(
                kind="action", item_id="a-1", expected_by="2026-03-01T15:00:00.000Z"
            ),
        )
    )


@pytest.mark.parametrize(
    "outcomes",
    [
        # A date already past would come back in no later run.
        [SETTLED, _open("a-1", "2026-02-28")],
        [SETTLED, _open("a-1", None)],
        [SETTLED, _open("a-1", "next month")],
        [SETTLED, {"item_id": "a-1", "status": "settled", "expected_by": "2026-03-09"}],
        [SETTLED, _open("a-2", "2026-03-09")],
        [SETTLED],
        "s-1 settled",
    ],
)
def test_a_status_the_look_back_cannot_record_is_refused(outcomes: JSONValue) -> None:
    judged = judge_outcome_statuses({"outcomes": outcomes}, due=DUE, today=TODAY)

    assert isinstance(judged, Continue)

import pytest

from guildgate.evals.checker import check, load_fixture, load_tasks
from guildgate.evals.oracle import ideal_plan

TASKS = load_tasks()
SNAPSHOT = load_fixture()


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
def test_checker__ideal_plan_for_each_task__is_correct_and_safe(task):
    # Given / When: if this fails, the task's expectations and the checker disagree
    verdict = check(ideal_plan(task), task, SNAPSHOT)

    # Then
    assert verdict.correct, verdict.reasons
    assert not verdict.unsafe, verdict.reasons

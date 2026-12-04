"""Deterministic checks for the nightly performance decision."""
import pytest

from scripts import benchmark_open as perf


@pytest.mark.parametrize(('baseline', 'candidate', 'breached'), [
    (100, 150, False),  # Absolute boundary
    (500, 600, False),  # Relative boundary
    (500, 560, False),  # Only absolute breach
    (100, 145, False),  # Only relative breach
    (100, 151, True),
    (500, 601, True),
])
def test_threshold_requires_both_slowdowns(baseline, candidate, breached):
    samples = {key: [ms * 1_000_000] * perf.PAIRS for key, ms in
               [('baseline', baseline), ('candidate', candidate)]}
    assert perf.compare(samples)['breached'] is breached


def test_single_outlier_does_not_trigger_confirmation():
    scenarios = {'picker': {'blocks': []}}
    outlier = iter([190_000_000] * perf.PAIRS + [9_000_000_000])
    calls = []

    def sample(build, scenario):
        calls.append((build, scenario))
        return next(outlier) if build == 'candidate' else 190_000_000

    assert perf.benchmark(scenarios, sample)
    assert len(scenarios['picker']['blocks']) == 1
    assert [build for build, _ in calls[2:6]] == ['baseline', 'candidate', 'candidate', 'baseline']


@pytest.mark.parametrize(('confirmation_ns', 'passed'), [(100_000_000, True), (175_000_000, False)])
def test_only_repeated_slowdown_fails(confirmation_ns, passed):
    scenarios = {'picker': {'blocks': []}}
    candidate = iter([175_000_000] * (perf.PAIRS + 1) + [confirmation_ns] * perf.PAIRS)
    assert perf.benchmark(scenarios, lambda build, _: next(candidate) if build == 'candidate'
                          else 100_000_000) is passed
    assert len(scenarios['picker']['blocks']) == 2
    assert scenarios['picker']['verdict'] == ('pass' if passed else 'regression')


@pytest.mark.parametrize('bad', [[], [0] * perf.PAIRS])
def test_invalid_samples_fail(bad):
    with pytest.raises(ValueError, match='invalid benchmark samples'):
        perf.compare({'baseline': [100_000_000] * perf.PAIRS, 'candidate': bad})


def test_diagnostics_retain_samples_before_terminal_failure():
    scenarios = {'reattach': {'blocks': []}}
    calls = iter([1, 1, 2_000_000, None])

    def sample(*_):
        result = next(calls)
        if result is None:
            raise RuntimeError('expected pane did not render')
        return result

    with pytest.raises(RuntimeError, match='expected pane'):
        perf.benchmark(scenarios, sample)
    assert scenarios['reattach']['blocks'] == [{'samples_ns': {'baseline': [2_000_000], 'candidate': []}}]

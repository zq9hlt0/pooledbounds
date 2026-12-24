import io
import itertools
import json
import random
import subprocess
import sys
from copy import deepcopy
from fractions import Fraction

import pytest

from pooledbounds import InvalidHistogram, Limits, compare_threshold_changes
from pooledbounds import cli


def snapshot(*histograms):
    return {'schema': 1, 'populations': 'disjoint-finite-observations',
            'histograms': [{'id': str(i), 'edges': list(map(str, edges)), 'counts': list(counts)}
                           for i, (edges, counts) in enumerate(histograms)]}


def objective(t, d):
    return {'threshold': str(t), 'minimum_delta': str(d)}


def exact(value):
    return Fraction(int(value['numerator']), int(value['denominator']))


def small_populations(document):
    # Half-integers hit all membership classes for these integer thresholds
    # and integer bucket endpoints, including a point in each unbounded tail.
    grid = [Fraction(i, 2) for i in range(-8, 9)]
    slots = []
    for histogram in document['histograms']:
        edges = [None, *map(int, histogram['edges']), None]
        for lo, hi, count in zip(edges, edges[1:], histogram['counts']):
            choices = [x for x in grid if (lo is None or lo < x) and (hi is None or x <= hi)]
            slots.extend([choices] * count)
    return itertools.product(*slots)


def test_proven_regression_despite_changed_window_size_and_bins():
    a, b = snapshot(((0, 2), (1, 8, 1))), snapshot(((1, 3), (12, 0, 8)))
    goals = [objective(2, 0), objective(2, '-.3'), objective(2, '-.4')]
    report = compare_threshold_changes(a, b, goals)
    assert report['change_status'] == 'VIOLATED'
    assert (report['before_total_count'], report['after_total_count']) == (10, 20)
    rows = report['objectives']
    assert [r['status'] for r in rows] == ['VIOLATED', 'SATISFIED', 'SATISFIED']
    assert exact(rows[0]['delta_min']) == exact(rows[0]['delta_max']) == Fraction(-3, 10)


def test_bound_inclusivity_and_reversibility():
    a, b = snapshot(((1,), (1, 2))), snapshot(((0, 2), (1, 2, 1)))
    goals = [objective(1, '-1'), objective(1, 0), objective(1, 1)]
    original = deepcopy((a, b, goals))
    one = compare_threshold_changes(a, b, goals)
    two = compare_threshold_changes(b, a, goals)
    first, second = one['objectives'][0], two['objectives'][0]
    assert (first['before_count_min'], first['before_count_max']) == (1, 1)
    assert (first['after_count_min'], first['after_count_max']) == (1, 3)
    assert exact(first['delta_min']) == -exact(second['delta_max']) == Fraction(-1, 12)
    assert exact(first['delta_max']) == -exact(second['delta_min']) == Fraction(5, 12)
    assert [row['status'] for row in one['objectives']] == ['SATISFIED', 'INDETERMINATE', 'VIOLATED']
    assert (a, b, goals) == original
    uncertain = compare_threshold_changes(snapshot(((1,), (1, 1))),
                                          snapshot(((0, 2), (0, 2, 0))), [objective(1, '.5')])
    assert exact(uncertain['objectives'][0]['delta_max']) == Fraction(1, 2)
    assert uncertain['change_status'] == 'INDETERMINATE'


def test_independent_raw_population_oracle_and_joint_verdict():
    rng = random.Random(8534)
    thresholds = (-1, 0, 1)
    grids = [(), (-1, 1), (0,), (-2, -1, 0, 1, 2), (-2, 1, 2)]

    def random_snapshot():
        layouts = [rng.choice(grids) for _ in range(rng.randint(1, 3))]
        counts = [[0] * (len(edges) + 1) for edges in layouts]
        for _ in range(rng.randint(1, 3)):
            group = rng.randrange(len(layouts))
            counts[group][rng.randrange(len(counts[group]))] += 1
        return snapshot(*zip(layouts, counts))

    def fractions(document):
        return {tuple(Fraction(sum(x <= t for x in population), len(population))
                      for t in thresholds) for population in small_populations(document)}

    for _ in range(100):
        before, after = random_snapshot(), random_snapshot()
        targets = [rng.choice(('-1', '-.5', '0', '.5', '1')) for _ in thresholds]
        rows = [objective(t, target) for t, target in zip(thresholds, targets)]
        possibilities = {tuple(b - a for a, b in zip(old, new))
                         for old, new in itertools.product(fractions(before), fractions(after))}
        actual = compare_threshold_changes(before, after, rows)
        for i, result in enumerate(actual['objectives']):
            changes = [v[i] for v in possibilities]
            assert exact(result['delta_min']) == min(changes)
            assert exact(result['delta_max']) == max(changes)
        accepted = [all(d >= Fraction(t) for d, t in zip(deltas, targets)) for deltas in possibilities]
        verdict = 'SATISFIED' if all(accepted) else 'INDETERMINATE' if any(accepted) else 'VIOLATED'
        assert actual['change_status'] == verdict


@pytest.mark.parametrize('goals', [[], {}, [{'threshold': '0'}], [objective(1, '1.1')],
                                  [objective(0, '-1.1')], [objective('nan', '0')],
                                  [{'threshold': 1, 'minimum_delta': '0'}],
                                  [objective(1, '-.1')] * 1001])
def test_invalid_objectives(goals):
    a = snapshot(((1,), (1, 1)))
    with pytest.raises(InvalidHistogram):
        compare_threshold_changes(a, a, goals)


def test_combined_work_limit_and_per_snapshot_validation():
    a = snapshot(((1,), (1, 1)))
    rows = [objective(1, 0)]
    assert compare_threshold_changes(a, a, rows, limits=Limits(max_query_bucket_work=8))['change_status'] == 'SATISFIED'
    with pytest.raises(InvalidHistogram, match='combined'):
        compare_threshold_changes(a, a, rows, limits=Limits(max_query_bucket_work=7))
    with pytest.raises(InvalidHistogram, match='after population: empty'):
        compare_threshold_changes(a, snapshot(((1,), (0, 0))), rows)
    with pytest.raises(InvalidHistogram, match='before population: counts'):
        compare_threshold_changes(snapshot(((1,), (True, 0))), a, rows)
    with pytest.raises(InvalidHistogram, match='limits'):
        compare_threshold_changes(a, a, rows, limits={})


def test_cli_codes_options_and_stream_failures(tmp_path, monkeypatch, capsys):
    old = tmp_path / 'before.json'
    new = tmp_path / 'after.json'
    old.write_text(json.dumps(snapshot(((1,), (1, 2)))))
    new.write_text(json.dumps(snapshot(((0, 2), (1, 2, 1)))))
    options = '--baseline', str(old), '--change-objective'

    def run(*args, input=None):
        return subprocess.run([sys.executable, '-m', 'pooledbounds', *args],
                              input=input, capture_output=True, check=False, timeout=7)

    for target, code, status in [('-1', 0, 'SATISFIED'), ('1', 1, 'VIOLATED'),
                                 ('0', 3, 'INDETERMINATE')]:
        result = run(str(new), *options, f'1={target}')
        assert result.returncode == code
        assert json.loads(result.stdout)['change_status'] == status
    assert run('-', *options, '1=0', input=new.read_bytes()).returncode == 3
    assert run(str(new), '--baseline', '-', '--change-objective', '1=0', input=old.read_bytes()).returncode == 3
    for arguments in [(str(new), *options, '1=0', '--threshold', '1'),
                      (str(new), *options, '1=0', '--objective', '1=.5'),
                      (str(new), *options, '1=0', '--quantile', '.5'),
                      (str(new), *options[:2]),
                      (str(new), '--change-objective', '1=0'),
                      ('-', '--baseline', '-', '--change-objective', '1=0'),
                      (str(new), *options, '1=0=0')]:
        result = run(*arguments)
        assert result.returncode == 2
        assert json.loads(result.stdout)['status'] == 'INVALID'
    monkeypatch.setattr(cli, 'MAX_INPUT_BYTES', old.stat().st_size + new.stat().st_size - 1)
    assert cli.main([str(new), *options, '1=0']) == 2
    assert 'input byte limit exceeded' in capsys.readouterr().out
    monkeypatch.setattr(cli, 'MAX_INPUT_BYTES', old.stat().st_size + new.stat().st_size)

    class Short(io.StringIO):
        def write(self, text):
            return super().write(text[:5])

    sink = Short()
    with monkeypatch.context() as m:
        m.setattr(sys, 'stdout', sink)
        assert cli.main([str(new), *options, '1=0']) == 2
        assert sys.stdout is sink and not sink.closed

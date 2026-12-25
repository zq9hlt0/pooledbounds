import copy
from fractions import Fraction
from itertools import product
import json
import random

import pytest

from pooledbounds import InvalidHistogram, Limits, analyze, evaluate_cumulative_interval
from pooledbounds.cli import main


def pair(start=(10, 30, 5), end=(11, 32, 5)):
    def snapshot(counts):
        return {'series': 'synthetic', 'unit': 'ms',
                'bucket_representation': 'per-bucket-upper-inclusive',
                'edges': ['0', '2'], 'counts': list(counts)}
    return {'schema': 'pooledbounds-cumulative-pair-v1', 'same_series': True,
            'no_reset': True, 'start': snapshot(start), 'end': snapshot(end)}


def test_incrementing_pair_derives_one_replayable_population():
    document = pair()
    original = copy.deepcopy(document)
    report = evaluate_cumulative_interval(document, thresholds=['1'])
    assert report['schema'] == 'pooledbounds-cumulative-interval-v1'
    assert report['interval']['histograms'] == [
        {'id': 'synthetic', 'edges': ['0', '2'], 'counts': [1, 2, 0]}]
    assert report['bounds'] == analyze(report['interval'], quantiles=(), thresholds=['1'])
    assert report['bounds']['total_count'] == 3
    row = report['bounds']['thresholds'][0]
    assert (row['count_min'], row['count_max']) == (1, 3)
    assert row['fraction_min'] == {'numerator': '1', 'denominator': '3'}
    assert row['fraction_max'] == {'numerator': '1', 'denominator': '1'}
    assert report['same_series_and_no_reset'] == 'caller-declared, not verified'
    assert report['unit'] == 'ms' and document == original
    report['interval']['histograms'][0]['edges'].clear()
    assert document == original


@pytest.mark.parametrize('counts', [(10, 30, 5), (0, 0, 0)])
def test_unchanged_counters_keep_existing_empty_population_behavior(counts):
    with pytest.raises(InvalidHistogram, match='empty pooled population'):
        evaluate_cumulative_interval(pair(counts, counts), thresholds=['0'])


def test_zero_start_is_admitted_and_open_tail_preserved():
    report = evaluate_cumulative_interval(pair((0, 0, 0), (0, 0, 4)), thresholds=['2'])
    r = report['bounds']['thresholds'][0]
    assert (r['count_min'], r['count_max']) == (0, 0)
    assert report['bounds']['total_count'] == 4


def test_decrease_rejected_even_with_net_growth():
    with pytest.raises(InvalidHistogram, match='decreased in bucket 1'):
        evaluate_cumulative_interval(pair(end=(90, 29, 6)), thresholds=['1'])


@pytest.mark.parametrize('field,value', [
    ('same_series', False), ('no_reset', False), ('no_reset', 1),
    ('same_series', 'true'), ('schema', 1), ('schema', 'cumulative'),
])
def test_attestation_is_explicit_not_inferred_from_increasing_counts(field, value):
    document = pair()
    document[field] = value
    with pytest.raises(InvalidHistogram, match='explicit same_series and no_reset'):
        evaluate_cumulative_interval(document, thresholds=['1'])
    del document[field]
    with pytest.raises(InvalidHistogram, match='explicit same_series and no_reset'):
        evaluate_cumulative_interval(document, thresholds=['1'])


@pytest.mark.parametrize('field,value,error', [
    ('series', 'other', 'same series and unit'), ('unit', 's', 'same series and unit'),
    ('unit', ' ms', 'same series and unit'), ('series', '   ', 'nonblank string'),
    ('bucket_representation', 'cumulative-across-buckets', 'representation'),
    ('edges', ['0', '2.0000000000000000001'], 'matching ordered edge'),
    ('edges', ['2', '0'], 'strictly increasing'), ('edges', [0, '2'], 'bounded-length'),
    ('counts', [11, 32], 'one more entry'), ('counts', [11, 32, 4.0], 'nonnegative integers'),
    ('counts', [11, 32, True], 'nonnegative integers'), ('counts', [11, 32, -1], 'nonnegative integers'),
])
def test_incompatible_or_invalid_metadata(field, value, error):
    document = pair()
    document['end'][field] = value
    with pytest.raises(InvalidHistogram, match=error):
        evaluate_cumulative_interval(document, thresholds=['1'])


def test_equal_decimal_spellings_have_the_same_edges_without_rounding():
    document = pair()
    document['end']['edges'] = ['-0e3', '20e-1']
    report = evaluate_cumulative_interval(document, thresholds=['1'])
    assert report['interval']['histograms'][0]['edges'] == ['0', '2']


def test_whole_line_bucket_and_equal_internal_prefix():
    document = pair((4,), (7,))
    for snapshot in ('start', 'end'):
        document[snapshot]['edges'] = []
    result = evaluate_cumulative_interval(document, thresholds=['0'])['bounds']
    assert (result['thresholds'][0]['count_min'], result['thresholds'][0]['count_max']) == (0, 3)


@pytest.mark.parametrize('limits,thresholds,error', [
    (Limits(max_buckets=2), ['1'], 'bucket limit'),
    (Limits(max_total_count=46), ['1'], 'total observation count'),
    (Limits(max_query_bucket_work=3), ['1'], 'query/bucket work'),
    (Limits(), [], '1 to 1000 thresholds'), (Limits(), '1', '1 to 1000 thresholds'),
    (Limits(), ['1'] * 1001, '1 to 1000 thresholds'),
    (Limits(), ['nan'], 'invalid finite decimal'),
    ({}, ['1'], 'limits must be Limits'),
])
def test_limits_stay_in_force(limits, thresholds, error):
    with pytest.raises(InvalidHistogram, match=error):
        evaluate_cumulative_interval(pair(), thresholds=thresholds, limits=limits)


def test_tiny_exhaustive_realizations_match_interval_bounds():
    rng = random.Random(715402)
    for _ in range(300):
        start = [rng.randrange(7) for _ in range(3)]
        delta = [rng.randrange(3) for _ in range(3)]
        end = [x + y for x, y in zip(start, delta)]
        if not sum(delta):
            continue
        representatives = [(-1, 0), (1, 2), (3, 4)]
        options = [values for values, count in zip(representatives, delta) for _ in range(count)]
        populations = list(product(*options))
        bounds = evaluate_cumulative_interval(pair(start, end), thresholds=['0', '1', '2'])['bounds']
        assert bounds['total_count'] == len(options)
        for threshold, result in zip((0, 1, 2), bounds['thresholds']):
            counts = [sum(value <= threshold for value in population) for population in populations]
            assert (result['count_min'], result['count_max']) == (min(counts), max(counts))
            for key, expected in [('fraction_min', min(counts)), ('fraction_max', max(counts))]:
                f = result[key]
                assert Fraction(int(f['numerator']), int(f['denominator'])) == Fraction(expected, len(options))


def test_cli_opt_in_and_mode_isolation(tmp_path, capsys):
    path = tmp_path / 'pair.json'
    path.write_text(json.dumps(pair()))
    args = [str(path), '--interval-from-snapshots', '--threshold', '1']
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['schema'] == 'pooledbounds-cumulative-interval-v1'
    for invalid in ([str(path), '--threshold', '1'], args[:2], args + ['--quantile', '.5'],
                    args + ['--objective', '1=1'], args + ['--baseline', str(path)],
                    args + ['--change-objective', '1=0']):
        assert main(invalid) == 2
        assert json.loads(capsys.readouterr().out)['status'] == 'INVALID'
    path.write_text(json.dumps(pair((0, 0, 0), (0, 0, 0))))
    assert main(args) == 2
    assert 'empty pooled population' in json.loads(capsys.readouterr().out)['error']


def test_cli_rejects_duplicate_attestation(tmp_path, capsys):
    path = tmp_path / 'pair.json'
    raw = json.dumps(pair()).replace('"no_reset": true', '"no_reset": false, "no_reset": true')
    path.write_text(raw)
    assert main([str(path), '--interval-from-snapshots', '--threshold', '1']) == 2
    assert json.loads(capsys.readouterr().out)['error'] == 'duplicate JSON key'

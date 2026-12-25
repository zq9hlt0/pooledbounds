"""Explicit temporal subtraction of disjoint-bucket cumulative counts."""
import hashlib
import json

from .core import InvalidHistogram, Limits, analyze, number


_PAIR_SCHEMA = 'pooledbounds-cumulative-pair-v1'
_BUCKET_REPRESENTATION = 'per-bucket-upper-inclusive'


def _snapshot(snapshot, name, limits):
    if (type(snapshot) is not dict or
            snapshot.keys() != {'series', 'unit', 'bucket_representation', 'edges', 'counts'}):
        raise InvalidHistogram(f'{name}: expected series, unit, bucket_representation, edges and counts')
    for label, max_length in (('series', 256), ('unit', 64)):
        value = snapshot[label]
        if type(value) is not str or not value.strip() or len(value) > max_length:
            raise InvalidHistogram(f'{name}: {label} must be a nonblank string up to {max_length} characters')
    if snapshot['bucket_representation'] != _BUCKET_REPRESENTATION:
        raise InvalidHistogram(f'{name}: only per-bucket-upper-inclusive representation is supported')
    edges, counts = snapshot['edges'], snapshot['counts']
    if type(edges) is not list or type(counts) is not list or len(counts) != len(edges) + 1:
        raise InvalidHistogram(f'{name}: counts must have one more entry than edges')
    if len(counts) > limits.max_buckets:
        raise InvalidHistogram(f'{name}: bucket limit exceeded')
    parsed = [number(edge, limits) for edge in edges]
    if any(a >= b for a, b in zip(parsed, parsed[1:])):
        raise InvalidHistogram(f'{name}: edges must be strictly increasing')
    total = 0
    for count in counts:
        if type(count) is not int or count < 0:
            raise InvalidHistogram(f'{name}: counts must be nonnegative integers per bucket')
        total += count
        if total > limits.max_total_count:
            raise InvalidHistogram(f'{name}: total observation count limit exceeded')
    return parsed


def evaluate_cumulative_interval(document, *, thresholds, limits=None):
    """Bound one interval, conditional on a caller-declared same-series, no-reset pair."""
    limits = Limits() if limits is None else limits
    if not isinstance(limits, Limits):
        raise InvalidHistogram('limits must be Limits')
    if (type(document) is not dict or
            document.keys() != {'schema', 'same_series', 'no_reset', 'start', 'end'} or
            document['schema'] != _PAIR_SCHEMA):
        raise InvalidHistogram('cumulative pair requires schema, start, end and explicit same_series and no_reset fields')
    if document['same_series'] is not True or document['no_reset'] is not True:
        raise InvalidHistogram('cumulative pair requires explicit same_series and no_reset true')
    if not isinstance(thresholds, (list, tuple)) or not 1 <= len(thresholds) <= 1000:
        raise InvalidHistogram('cumulative interval requires 1 to 1000 thresholds')

    start, end = document['start'], document['end']
    start_edges = _snapshot(start, 'start', limits)
    end_edges = _snapshot(end, 'end', limits)
    if start['series'] != end['series'] or start['unit'] != end['unit']:
        raise InvalidHistogram('cumulative snapshots require the same series and unit')
    if start_edges != end_edges:
        raise InvalidHistogram('cumulative snapshots require exactly matching ordered edge values')
    counts = []
    for i, (old, new) in enumerate(zip(start['counts'], end['counts'])):
        if new < old:
            raise InvalidHistogram(f'cumulative count decreased in bucket {i}')
        counts.append(new - old)

    interval = {'schema': 1, 'populations': 'disjoint-finite-observations', 'histograms': [
        {'id': start['series'], 'edges': list(start['edges']), 'counts': counts}]}
    bounds = analyze(interval, quantiles=(), thresholds=thresholds, limits=limits)
    canonical = json.dumps(document, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    return {'schema': 'pooledbounds-cumulative-interval-v1', 'status': bounds['status'],
            'pair_sha256': hashlib.sha256(canonical.encode()).hexdigest(),
            'series': start['series'], 'unit': start['unit'],
            'same_series_and_no_reset': 'caller-declared, not verified',
            'interval': interval, 'bounds': bounds}

"""Tight threshold-fraction changes between independently declared snapshots."""
from fractions import Fraction

from .core import InvalidHistogram, Limits, _population, number, rational


def _count_interval(buckets, threshold):
    minimum = maximum = 0
    for _, _, lower, upper, count in buckets:
        if upper is not None and upper <= threshold:
            minimum += count
        if lower is None or lower < threshold:
            maximum += count
    return minimum, maximum


def compare_threshold_changes(before, after, objectives, *, limits=None):
    """Check minimum after-minus-before changes in the fraction <= a threshold.

    The two snapshots must describe independently variable populations in the
    same units. This is not a paired comparison, counter diff or confidence
    interval. Each objective takes decimal strings for threshold and
    minimum_delta, a signed fraction in [-1, 1].
    """
    limits = Limits() if limits is None else limits
    if not isinstance(limits, Limits):
        raise InvalidHistogram('limits must be Limits')
    if not isinstance(objectives, (list, tuple)) or not 1 <= len(objectives) <= 1000:
        raise InvalidHistogram('change objectives must contain 1 to 1000 entries')
    queries = []
    for objective in objectives:
        if not isinstance(objective, dict) or set(objective) != {'threshold', 'minimum_delta'}:
            raise InvalidHistogram('change objective requires exactly threshold and minimum_delta')
        threshold = number(objective['threshold'], limits)
        target = number(objective['minimum_delta'], limits)
        if not -1 <= target <= 1:
            raise InvalidHistogram('minimum_delta must be between -1 and 1')
        queries.append((threshold, target))

    try:
        old, before_total = _population(before, limits)
    except InvalidHistogram as exc:
        raise InvalidHistogram(f'before population: {exc}') from exc
    try:
        new, after_total = _population(after, limits)
    except InvalidHistogram as exc:
        raise InvalidHistogram(f'after population: {exc}') from exc
    if 2 * len(queries) * (len(old) + len(new)) > limits.max_query_bucket_work:
        raise InvalidHistogram('combined change-objective query/bucket work limit exceeded')

    rows = []
    for threshold, target in queries:
        old_min, old_max = _count_interval(old, threshold)
        new_min, new_max = _count_interval(new, threshold)
        lower = Fraction(new_min, after_total) - Fraction(old_max, before_total)
        upper = Fraction(new_max, after_total) - Fraction(old_min, before_total)
        if lower >= target:
            status = 'SATISFIED'
        elif upper < target:
            status = 'VIOLATED'
        else:
            status = 'INDETERMINATE'
        rows.append({'threshold': rational(threshold), 'minimum_delta': rational(target),
                     'before_count_min': old_min, 'before_count_max': old_max,
                     'after_count_min': new_min, 'after_count_max': new_max,
                     'delta_min': rational(lower), 'delta_max': rational(upper), 'status': status})
    statuses = {row['status'] for row in rows}
    overall = ('VIOLATED' if 'VIOLATED' in statuses else
               'INDETERMINATE' if 'INDETERMINATE' in statuses else 'SATISFIED')
    return {'schema': 'pooledbounds-threshold-changes-v1', 'status': 'BOUNDS_IN_DECLARED_MODEL',
            'change_status': overall, 'before_total_count': before_total,
            'after_total_count': after_total, 'objectives': rows,
            'assumptions': ['independently variable before and after populations',
                            'matching units', 'disjoint histograms within each snapshot',
                            'finite observations and lower-open upper-closed buckets'],
            'excluded': ['paired observations', 'counter reset handling',
                         'statistical confidence', 'proof of telemetry completeness']}

"""Offline JSON histogram envelopes. Does not fetch, install, or query a server."""
import argparse
import json
import inspect
import os
import sys
from .changes import compare_threshold_changes
from .core import InvalidHistogram, analyze
from .cumulative import evaluate_cumulative_interval
from .objectives import evaluate_objectives

MAX_INPUT_BYTES = 8 * 1024 * 1024


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidHistogram('duplicate JSON key')
        result[key] = value
    return result


def _read_document(path, budget):
    if path == '-':
        if sys.stdin is None:
            raise InvalidHistogram('standard input is unavailable')
        raw = sys.stdin.buffer.read(budget + 1)
    else:
        with open(path, 'rb') as stream:
            raw = stream.read(budget + 1)
    if len(raw) > budget:
        raise InvalidHistogram('input byte limit exceeded')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=_object), len(raw)


def _pairs(values, option, field, label):
    result = []
    for value in values:
        if value.count('=') != 1:
            raise InvalidHistogram(f'{option} must be THRESHOLD={label}')
        threshold, target = value.split('=')
        result.append({'threshold': threshold, field: target})
    return result


class _PlainFormatter(argparse.HelpFormatter):
    def __init__(self, *args, **kwargs):
        # 3.14 creates formatters with their own color=True default before
        # applying the parser's color option. Disable both independent probes.
        if 'color' in inspect.signature(argparse.HelpFormatter).parameters:
            kwargs['color'] = False
        super().__init__(*args, **kwargs)


def _execute(argv=None):
    # Python 3.14 argparse probes stdout for color support during setup, even
    # for ordinary report commands. Embedded callers may supply closed/minimal
    # streams; the CLI output boundary, not color discovery, must handle them.
    options = {'color': False} if 'color' in inspect.signature(argparse.ArgumentParser).parameters else {}
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=_PlainFormatter, **options)
    parser.add_argument('input', help='JSON file, or - for standard input')
    parser.add_argument('--quantile', action='append', help='decimal in (0,1]; repeatable')
    parser.add_argument('--threshold', action='append', default=[], help='finite decimal; repeatable')
    parser.add_argument('--objective', action='append', help='THRESHOLD=MINIMUM_FRACTION; repeatable; exclusive with query options')
    parser.add_argument('--baseline', help='before snapshot for change objectives; input is the after snapshot')
    parser.add_argument('--change-objective', action='append',
                        help='THRESHOLD=MINIMUM_DELTA; repeatable; requires --baseline')
    parser.add_argument('--interval-from-snapshots', action='store_true',
                        help='bound a declared no-reset cumulative pair; requires --threshold')
    args = parser.parse_args(argv)
    try:
        codes = {'SATISFIED': 0, 'VIOLATED': 1, 'INDETERMINATE': 3}
        if args.interval_from_snapshots:
            if (args.baseline is not None or args.change_objective is not None or
                    args.objective is not None or args.quantile is not None):
                raise InvalidHistogram('cumulative interval cannot be combined with other modes or quantiles')
            document, _ = _read_document(args.input, MAX_INPUT_BYTES)
            result = evaluate_cumulative_interval(document, thresholds=args.threshold)
            code = 0
        elif args.baseline is not None or args.change_objective is not None:
            if args.baseline is None or args.change_objective is None:
                raise InvalidHistogram('changes require both --baseline and --change-objective')
            if args.quantile is not None or args.threshold or args.objective is not None:
                raise InvalidHistogram('change objectives cannot be combined with single-snapshot options')
            if args.baseline == args.input == '-':
                raise InvalidHistogram('at most one snapshot can use standard input')
            objectives = _pairs(args.change_objective, 'change objective', 'minimum_delta', 'MINIMUM_DELTA')
            before, used = _read_document(args.baseline, MAX_INPUT_BYTES)
            after, _ = _read_document(args.input, MAX_INPUT_BYTES - used)
            result = compare_threshold_changes(before, after, objectives)
            code = codes[result['change_status']]
        elif args.objective is not None:
            if args.quantile is not None or args.threshold:
                raise InvalidHistogram('objectives cannot be combined with quantile or threshold options')
            document, _ = _read_document(args.input, MAX_INPUT_BYTES)
            objectives = _pairs(args.objective, 'objective', 'minimum_fraction', 'MINIMUM_FRACTION')
            result = evaluate_objectives(document, objectives)
            code = codes[result['objective_status']]
        else:
            document, _ = _read_document(args.input, MAX_INPUT_BYTES)
            result = analyze(document, quantiles=args.quantile if args.quantile is not None else
                             ['0.5', '0.95', '0.99'], thresholds=args.threshold)
            code = 0
    except (InvalidHistogram, ValueError, OSError, UnicodeError, RecursionError) as exc:
        result, code = {'schema': 1, 'status': 'INVALID', 'error': str(exc)}, 2
    try:
        output = json.dumps(result, sort_keys=True) + '\n'
        if sys.stdout.write(output) != len(output):
            raise OSError('incomplete report write')
        sys.stdout.flush()
    except (OSError, ValueError, AttributeError):
        return 2, True
    return code, False


def main(argv=None):
    """Run without closing or redirecting caller-owned output streams."""
    return _execute(argv)[0]


def entrypoint():
    """Process runner: stop a failed stdout from failing again at shutdown."""
    code, output_failed = _execute()
    if output_failed:
        # An unsuccessful flush can leave bytes buffered. Python retries at
        # interpreter shutdown and overrides SystemExit(2) with exit 120.
        # Only the executable runner may redirect its process-owned stdout.
        try:
            stdout_fd = sys.stdout.fileno()
            null_fd = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(null_fd, stdout_fd)
            finally:
                if null_fd != stdout_fd:
                    os.close(null_fd)
        except (OSError, ValueError, AttributeError):
            # Custom process streams need not expose a working descriptor.
            sys.stdout = open(os.devnull, 'w')
    return code


if __name__ == '__main__':
    sys.exit(entrypoint())

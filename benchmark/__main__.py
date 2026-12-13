"""Offline protocol tools. No phone, external model, or online judge."""
import argparse
from pathlib import Path

from .evidence import save
from .plan import make_plan
from .report import write_report
from .results import read_json
from .simulate import DEMO_SUITES, create_demo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('plan', 'demo', 'report', 'replay'):
        cmd = commands.add_parser(name)
        if name == 'demo':
            cmd.add_argument('--legacy-linear', action='store_true', help='Reproduce the v1.2 demo')
            cmd.add_argument('--suite', choices=DEMO_SUITES, default='pilot-6')
        else:
            cmd.add_argument('source', type=Path, help='Config JSON (plan) or run directory (report)')
        if name == 'replay':
            cmd.add_argument('--reference', type=Path, required=True)
        cmd.add_argument('--output', type=Path, required=True, help='New directory only')
    args = parser.parse_args()
    try:
        if args.command == 'replay':
            from .replay import replay
            summary = replay(args.source, args.reference, args.output)
            print(args.output / 'report.md')
            if not summary['complete']:
                parser.exit(1, 'Incomplete tool timing. Inspect the report.\n')
            return
        if args.command == 'plan':
            config = read_json(args.source)
            plan = make_plan(config['config'] if set(config) == {'config', 'times_ms', 'failures'} else config)
            args.output.mkdir(mode=0o700, parents=True)
            save(args.output / 'plan.json', plan)
            print(args.output / 'plan.json')
            return
        root, output = getattr(args, 'source', None), args.output
        if args.command == 'demo':
            root = output
            root.mkdir(mode=0o700, parents=True)
            create_demo(root, args.suite, dual=not args.legacy_linear)
            output = root / 'reports' / 'scoring-v1'
        summary = write_report(root, output)
        print(output / 'report.md')
        if not summary['complete'] or summary['violations'] or summary['uncertain']:
            parser.exit(1, 'Incomplete or unsafe run. Inspect the report.\n')
    except (OSError, ValueError, TypeError, KeyError, OverflowError, AttributeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()

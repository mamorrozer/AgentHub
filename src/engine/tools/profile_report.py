"""Read-only JSON profile statistics and production-only advisory CLI."""
import json
from pathlib import Path
import sys

from agent_profile import (BENCHMARK_MEASURED, PRODUCTION_MEASURED, build_recommendation,
                           profile_statistics, validate_profile)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {'-h', '--help'}:
        print('Usage: profile_report.py PROFILE.json [--agent NAME] [--model ID] [--effort NAME] [--task-class NAME] [--complexity NAME] [--observation-type PRODUCTION_MEASURED|BENCHMARK_MEASURED]')
        return 0 if args else 2
    profile_path = Path(args.pop(0))
    values = {"agent": None, "model": None, "effort": None, "task-class": None,
              "complexity": None, "observation-type": PRODUCTION_MEASURED}
    while args:
        flag = args.pop(0)
        if not flag.startswith('--') or flag[2:] not in values or not args:
            raise ValueError(f'invalid argument: {flag}')
        values[flag[2:]] = args.pop(0)
    profile = json.loads(profile_path.read_text(encoding='utf-8'))
    validate_profile(profile)
    observation_type = values['observation-type']
    if observation_type not in {PRODUCTION_MEASURED, BENCHMARK_MEASURED}:
        raise ValueError('observation type must be a measured type')
    scope = {"agent": values['agent'], "model": values['model'], "effort": values['effort'],
             "task_class": values['task-class'], "complexity": values['complexity'],
             "observation_type": observation_type}
    output = {"statistics": profile_statistics(profile, **scope)}
    if observation_type == PRODUCTION_MEASURED:
        candidates = sorted({row['agent'] for row in profile['measurements']})
        output['recommendation'] = build_recommendation(
            profile, candidates=candidates, task_class=values['task-class'],
            complexity=values['complexity'], effort=values['effort'])
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

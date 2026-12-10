"""Read-only production preflight and explicit operator key provisioning tools."""
import argparse
import json
import sys

from .broker import Deployment, ProductionHostBroker
from .keys import CngKeyProvider, KeyProviderError, KeyPurpose


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='operation',required=True)
    doctor = commands.add_parser('doctor',help='read-only: never creates keys/state/services')
    doctor.add_argument('--deployment',help='public deployment JSON with identity pins only')
    for operation in ('key-create','key-public'):
        command = commands.add_parser(operation)
        command.add_argument('--name',required=True)
        command.add_argument('--purpose',required=True,choices=[p.value for p in KeyPurpose])
    args = parser.parse_args(argv)
    try:
        if args.operation == 'doctor':
            deployment = None
            if args.deployment:
                with open(args.deployment,encoding='utf-8') as source:
                    deployment = Deployment.from_dict(json.load(source))
            result = ProductionHostBroker(deployment=deployment).doctor()
            code = 2
        else:
            operation = CngKeyProvider.provision if args.operation=='key-create' else CngKeyProvider.open
            with operation(args.name,KeyPurpose(args.purpose)) as key:
                result = dict(schema='agenthub.cng-public-identity/1',**key.public_identity())
            code = 0
    except (KeyProviderError,OSError,ValueError) as exc:
        # Exceptions contain operation/error codes, never payloads or private bytes.
        result = dict(status='BLOCKED',reason_code=type(exc).__name__,detail=str(exc))
        code = 2
    print(json.dumps(result,ensure_ascii=False,sort_keys=True,indent=2))
    return code


if __name__=='__main__':
    sys.exit(main())

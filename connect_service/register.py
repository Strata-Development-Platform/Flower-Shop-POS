"""Prepare the two halves of one shop registration without handling Stripe API keys."""
import argparse
import json
import os
import re
import secrets
from pathlib import Path

from .service import digest, valid_origin


def prepare(directory, shop, origin, service, mode):
    if (not re.fullmatch('[a-z0-9_-]{1,80}', shop) or not valid_origin(origin)
            or not valid_origin(service) or origin == service or mode not in ('test','live')):
        raise ValueError('Use a unique shop ID and distinct HTTPS origins without trailing slashes.')
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    token = secrets.token_urlsafe(32)
    shop_config = dict(shop=shop, origin=origin, service=service, mode=mode, token=token)
    entry = {shop:dict(origin=origin, token_sha256=digest(token))}
    for name, data in [('stripe-onboarding',shop_config),('registry-entry.json',entry)]:
        fd=os.open(directory/name,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,'w') as f:
            json.dump(data,f,indent=2)
            f.write('\n')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shop',required=True)
    parser.add_argument('--origin',required=True)
    parser.add_argument('--service',required=True)
    parser.add_argument('--mode',required=True,choices=['test','live'])
    parser.add_argument('--output',required=True,type=Path,help='New private folder outside the checkout')
    args=parser.parse_args()
    if (not args.output.is_absolute() or
            args.output.resolve().is_relative_to(Path(__file__).resolve().parents[1])):
        parser.error('Choose an absolute output path outside the checkout.')
    try:
        prepare(args.output,args.shop,args.origin,args.service,args.mode)
    except (ValueError,OSError):
        parser.error('Check shop ID, origins, parent permissions and that the output directory is new.')
    print('Registration prepared. Keep stripe-onboarding private. Add registry-entry.json to the service shop mapping.')

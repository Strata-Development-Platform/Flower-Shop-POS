"""Opt-in localhost Stripe Connect sandbox. Never take a merchant ID from the browser."""
import re
from urllib.parse import urlsplit
from uuid import uuid4

if __package__:
    from . import stripe_gateway, stripe_settings
else:
    import stripe_gateway, stripe_settings


def check_origin(config,origin):
    if config and 'platform_account' in config and config['connect_origin']!=origin:
        raise ValueError('Open the configured local HTTPS shop to test Stripe Connect.')


def gateway(config,origin):
    """The only payment gateway factory for shop requests, including recovery."""
    if not config:
        raise ValueError('Save Stripe test keys first.')
    if 'platform_account' not in config:
        return stripe_gateway.StripeTestGateway(config['secret_key'])
    check_origin(config,origin)
    account=config['connected_account']
    if not account or account==config['platform_account']:
        raise ValueError('Finish connecting the test florist first.')
    return stripe_gateway.StripeTestGateway(config['secret_key'],connected_account=account)


def readiness(client):
    account=client.verified_account()
    capabilities=account.get('capabilities')
    cards=(isinstance(capabilities,dict) and capabilities.get('card_payments')=='active'
           and account.get('charges_enabled') is True)
    return {'account':account['id'],'cards':cards,'payouts':account.get('payouts_enabled') is True,
            'submitted':account.get('details_submitted') is True}


def require_cards(client):
    if client.connected_account and not readiness(client)['cards']:
        raise ValueError('Complete Stripe test onboarding before testing a card.')


def setup(path,config,origin,action):
    """Called under the per-installation config lock after administrator checks."""
    if not config or 'platform_account' not in config:
        raise ValueError('The operator must configure a local Connect sandbox first.')
    check_origin(config,origin)
    if action=='status':
        client=gateway(config,origin)
        client.test_connection()
        return readiness(client)
    if action not in ('create','resume'):
        raise ValueError('Invalid Stripe setup action.')
    platform=stripe_gateway.StripeTestGateway(config['secret_key'])
    if platform.account_id()!=config['platform_account']:
        raise ValueError('Check the configured Stripe sandbox account.')
    platform.test_connection()
    if action=='create':
        if config['connected_account'] or config['setup_reference']:
            raise ValueError('A test florist setup already exists. Check its status.')
        ref=uuid4().hex
        # A lost response must never cause creation of a second merchant.
        config={**config,'setup_reference':ref}
        stripe_settings.save(path,config)
        created=platform._request('core/accounts',v2=True,idempotency_key='pos_florist_'+ref,data={
            'display_name':'Local test florist','dashboard':'full','identity':{'country':'us'},
            'configuration':{'merchant':{'capabilities':{'card_payments':{'requested':True}}}},
            'defaults':{'currency':'usd','responsibilities':{
                'fees_collector':'stripe','losses_collector':'stripe'}},
            'metadata':{'pos_setup':ref}})
        account=created.get('id')
        if (created.get('object')!='v2.core.account' or created.get('livemode') is not False
                or created.get('dashboard')!='full' or not isinstance(account,str)
                or not re.fullmatch(r'acct_[A-Za-z0-9]{8,128}',account)
                or account==config['platform_account'] or not isinstance(created.get('metadata'),dict)
                or created['metadata'].get('pos_setup')!=ref):
            raise stripe_gateway.StripeUncertain('Could not verify the new test merchant.')
        config={**config,'connected_account':account}
        stripe_settings.save(path,config)
    client=gateway(config,origin)
    account=client.account_id()
    result=platform._request('core/account_links',v2=True,idempotency_key='pos_link_'+uuid4().hex,
        data={'account':account,'use_case':{'type':'account_onboarding','account_onboarding':{
            'configurations':['merchant'],'return_url':origin+'/stripe-uat/return',
            'refresh_url':origin+'/stripe-uat/refresh'}}})
    url=result.get('url')
    if (result.get('object')!='v2.core.account_link' or result.get('livemode') is not False
            or result.get('account')!=account or not isinstance(url,str)
            or not url.isascii() or not url.isprintable() or '\\' in url
            or not url.startswith(('https://connect.stripe.com/','https://accounts.stripe.com/'))
            or urlsplit(url).path in ('','/')):
        raise stripe_gateway.StripeUncertain('Could not verify the Stripe onboarding link.')
    return {'url':url}


def provision(path,config):
    """Install the initial binding once, without sending any payment or creating a merchant."""
    config=stripe_settings.validate_file(config)
    if 'platform_account' not in config or config['setup_reference'] is not None:
        raise ValueError('Expected an initial Connect configuration.')
    with stripe_settings.lock(path):
        if stripe_settings.read(path) is not None or path.with_name('stripe-test-readers').exists():
            raise ValueError('Use a new local shop without Stripe settings or reader assignments.')
        platform=stripe_gateway.StripeTestGateway(config['secret_key'])
        if platform.account_id()!=config['platform_account']:
            raise ValueError('The test key belongs to a different platform.')
        platform.test_connection()
        if config['connected_account']:
            client=gateway(config,config['connect_origin'])
            account=client.verified_account()
            client.test_connection()
            if account.get('type')!='standard' and (account.get('controller') or {}).get('stripe_dashboard',{}).get('type')!='full':
                raise ValueError('Expected a test florist with full Dashboard access.')
        stripe_settings.save(path,config)


def main():
    import argparse
    import getpass
    import os
    import sys
    import warnings
    from pathlib import Path

    parser=argparse.ArgumentParser(description='Configure a fresh, isolated local Stripe Connect test shop.')
    parser.add_argument('--origin',required=True,help='Local HTTPS origin, including port if needed')
    parser.add_argument('--platform',required=True,help='Expected sandbox platform account ID')
    parser.add_argument('--florist',help='Existing connected test florist ID for this shop only')
    args=parser.parse_args()
    if not sys.stdin.isatty() or not os.environ.get('POS_SECRET'):
        parser.error('Run in a private terminal with POS_SECRET set to the local test shop session key path.')
    path=Path(os.environ['POS_SECRET']).with_name('stripe-test-config')
    if not path.is_absolute() or not path.parent.is_dir() or path.parent.stat().st_mode & 0o077:
        parser.error('Use an absolute POS_SECRET path in a private directory (mode 0700).')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',getpass.GetPassWarning)
            provision(path,{'platform_account':args.platform,'connect_origin':args.origin,
                'connected_account':args.florist,'setup_reference':None,
                'publishable_key':getpass.getpass('Sandbox publishable key (hidden): '),
                'secret_key':getpass.getpass('Sandbox restricted key (hidden): ')})
    except (OSError,ValueError,getpass.GetPassWarning,stripe_gateway.StripeUncertain):
        parser.error('Could not verify or save setup. Check the private directory, existing configuration, account IDs and restricted test key permissions.')
    print('Sandbox configured. Open Shop Settings → Payment Processing → Stripe in the local POS.')


if __name__=='__main__':
    main()

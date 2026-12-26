"""Stripe API boundary for onboarding only. No payment or token storage APIs."""
import re
from urllib.parse import urlsplit

import stripe


class VerificationError(Exception):
    pass


class CreateRejected(Exception):
    """Stripe definitively rejected account creation: nothing was created."""
    def __init__(self, detail):
        self.detail = detail


def require(condition):
    if not condition:
        raise VerificationError()


class Provider:
    def __init__(self, config, *, http=None):
        self.live = config['mode'] == 'live'
        self.platform = config['platform']
        self.callback = config['service'] + '/oauth/callback'
        prefix = 'rk_live_' if self.live else 'rk_test_'
        require(re.fullmatch(prefix + r'[a-zA-Z0-9]{8,200}', config['key']))
        require(re.fullmatch(r'ca_[a-zA-Z0-9]{8,128}', config['client_id']))
        require(re.fullmatch(r'acct_[a-zA-Z0-9]{8,128}', self.platform))
        self.client = stripe.StripeClient(
            config['key'], client_id=config['client_id'], stripe_version='2026-12-16.endive',
            max_network_retries=0, http_client=http or stripe.RequestsClient(timeout=15))
        platform = self.client.v1.accounts.retrieve_current().to_dict()
        require(platform.get('id') == self.platform and platform.get('object') == 'account')
        require(self.client.v1.balance.retrieve().livemode is self.live)

    def merchant(self, account):
        require(isinstance(account, str) and re.fullmatch(r'acct_[a-zA-Z0-9]{8,128}', account)
                and account != self.platform)
        return account

    def authorize(self, state):
        return self.client.oauth.authorize_url({
            'scope': 'read_write', 'state': state, 'redirect_uri': self.callback})

    def exchange(self, code):
        result = self.client.oauth.token({'grant_type': 'authorization_code', 'code': code}).to_dict()
        require(result.get('scope') == 'read_write' and result.get('livemode') is self.live)
        account = self.merchant(result.get('stripe_user_id'))
        self.status(account)
        return account

    def disconnect(self, account):
        result = self.client.oauth.deauthorize({'stripe_user_id':self.merchant(account)}).to_dict()
        require(result.get('stripe_user_id') == account)

    def create(self, reference):
        try:
            result = self.client.v2.core.accounts.create({
                'dashboard': 'full', 'identity': {'country': 'us'},
                'configuration': {'merchant': {'capabilities': {'card_payments': {'requested': True}}}},
                'defaults': {'currency': 'usd', 'responsibilities': {
                    'fees_collector': 'stripe', 'losses_collector': 'stripe'}},
                'metadata': {'pos_setup': reference},
            }, options={'idempotency_key': 'florist_' + reference}).to_dict()
        except stripe.error.StripeError as exc:
            status = getattr(exc, 'http_status', None)
            err = getattr(exc, 'stripe_error', None) or {}
            if isinstance(status, int) and status < 500 and status not in (408, 409, 425):
                raise CreateRejected({'type': err.get('type'), 'code': err.get('code'),
                                      'param': err.get('param'), 'http_status': status}) from None
            raise
        require(result.get('object') == 'v2.core.account' and result.get('livemode') is self.live
                and result.get('dashboard') == 'full'
                and (result.get('metadata') or {}).get('pos_setup') == reference)
        return self.merchant(result.get('id'))

    def onboard(self, account, origin):
        result = self.client.v2.core.account_links.create({
            'account': self.merchant(account),
            'use_case': {'type': 'account_onboarding', 'account_onboarding': {
                'refresh_url': origin + '/stripe-connect-return?expired=1',
                'return_url': origin + '/stripe-connect-return'}},
        }).to_dict()
        url = result.get('url')
        require(result.get('object') == 'v2.core.account_link'
                and result.get('livemode') is self.live and result.get('account') == account
                and isinstance(url, str) and url.isascii() and url.isprintable() and '\\' not in url
                and url.startswith(('https://accounts.stripe.com/', 'https://connect.stripe.com/'))
                and len(urlsplit(url).path) > 1)
        return url

    def status(self, account):
        data = self.client.v1.accounts.retrieve(self.merchant(account)).to_dict()
        require(data.get('object') == 'account' and data.get('id') == account)
        dashboard = ((data.get('controller') or {}).get('stripe_dashboard') or {}).get('type')
        require(dashboard == 'full' or (not dashboard and data.get('type') == 'standard'))
        return {'account': account, 'submitted': data.get('details_submitted') is True,
                'cards': data.get('charges_enabled') is True
                and (data.get('capabilities') or {}).get('card_payments') == 'active',
                'payouts': data.get('payouts_enabled') is True}

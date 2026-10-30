"""Hourly provider-reported credit verification, independent of result budgets."""
import hashlib
import json
import math
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

CHECK_INTERVAL = 3600


class UsageResponseError(ValueError):
    """A safe diagnostic that never includes response data or credentials."""


def parse_usage_credits(payload):
    rows = payload.get('data') if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise UsageResponseError('expected a data array')
    credits = 0.0
    for row in rows:
        value = row.get('credits') if isinstance(row, dict) else None
        if type(value) not in (int, float, str):
            raise UsageResponseError('invalid credits field')
        try:
            value = float(value)
        except (ValueError, OverflowError):
            raise UsageResponseError('invalid credits field') from None
        if not math.isfinite(value) or value < 0:
            raise UsageResponseError('credits must be finite and nonnegative')
        credits += value
    if not math.isfinite(credits):
        raise UsageResponseError('invalid credit total')
    return int(credits) if credits.is_integer() else credits


class CreditUsage:
    def __init__(self, database, token, quota, request_allowed=None, session=""):
        self.session = session
        self.database = database
        self.token = token
        self.quota = quota
        self.request_allowed = request_allowed
        self.key = hashlib.sha256(token.encode()).hexdigest()

    def refresh(self):
        if self.request_allowed is not None and not self.request_allowed():
            return
        now = time.time()
        if not self.database.claim_credit_check(self.key, now, CHECK_INTERVAL, self.session):
            return
        request = Request('https://fr24api.flightradar24.com/api/usage?period=24h', headers={
            'Authorization': f'Bearer {self.token}', 'Accept': 'application/json',
            'Accept-Version': 'v1', 'User-Agent': 'feederboard',
        })
        try:
            with urlopen(request, timeout=2.5) as response:
                payload = json.load(response)
            credits = parse_usage_credits(payload)
            self.database.finish_credit_check(self.key, now, credits=credits)
        except (OSError, ValueError) as error:
            detail = (f'HTTP {error.code}' if isinstance(error, HTTPError) else
                      str(error) if isinstance(error, UsageResponseError) else type(error).__name__)
            self.database.finish_credit_check(self.key, now, error=f'FR24 usage check failed: {detail}')

    def snapshot(self):
        row = self.database.credit_check(self.key)
        attempted, checked, credits, error, session = row if row else (None, None, None, None, None)
        fresh = checked is not None and session == self.session and time.time() < checked + CHECK_INTERVAL
        exhausted = credits is not None and self.quota > 0 and credits >= self.quota
        reason = error or ('FR24 credit usage not verified' if not fresh else
                           'FR24 rolling 24-hour credit quota reached' if exhausted else None)
        return dict(enabled=True, quota=self.quota, credits_24h=credits, checked_at=checked,
                    next_check_at=attempted + (CHECK_INTERVAL if session == self.session else 60) if attempted is not None else None,
                    error=reason, blocked=bool(reason))

    def allowed(self):
        self.refresh()
        return not self.snapshot()['blocked']

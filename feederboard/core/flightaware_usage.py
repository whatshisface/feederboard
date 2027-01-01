"""Account-reported USD limits plus durable reservations for delayed billing."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import hashlib
import json
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

MICRODOLLARS = 1_000_000
# FlightAware reports costs with roughly ten minutes of latency. Include recent
# local calls in addition to reported costs, even when that double counts them.
REPORTING_LAG_SECONDS = 600
DAILY_LIMIT_REACHED = 'FlightAware daily USD limit reached'
MONTHLY_LIMIT_REACHED = 'FlightAware monthly USD limit reached'
SPEND_LIMIT_REASONS = frozenset({DAILY_LIMIT_REACHED, MONTHLY_LIMIT_REACHED})


def usd_units(value):
    if type(value) not in (str, int, float):
        raise ValueError('invalid USD cost')
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > 1_000_000_000:
            raise ValueError('invalid USD cost')
        return int((amount * MICRODOLLARS).to_integral_value(rounding=ROUND_CEILING))
    except InvalidOperation:
        raise ValueError('invalid USD cost') from None


def period_starts(now):
    current = datetime.fromtimestamp(now, timezone.utc)
    day = current.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(day.timestamp()), int(day.replace(day=1).timestamp())


class FlightAwareUsage:
    def __init__(self, database, token, daily_limit=1, monthly_limit=9.5,
                 interval=600, request_cost=.005, request_allowed=None):
        self.db = database
        self.token = token
        self.key = hashlib.sha256(token.encode()).hexdigest()
        self.daily_limit = usd_units(daily_limit)
        self.monthly_limit = usd_units(monthly_limit)
        self.request_cost = usd_units(request_cost)
        self.interval = interval
        self.request_allowed = request_allowed

    def _row(self):
        return self.db._connection.execute('''SELECT attempted_at, checked_at,
            day_start, month_start, day_cost, month_cost, error
            FROM flightaware_spend_usage WHERE token_hash = ?''', (self.key,)).fetchone()

    def refresh(self):
        if self.request_allowed is not None and not self.request_allowed():
            return
        now = time.time()
        day, month = period_starts(now)
        connection = self.db._connection
        with connection:
            connection.execute('BEGIN IMMEDIATE')
            previous = self._row()
            if previous and previous[0] is not None:
                same_period = previous[2:4] == (day, month)
                if now < previous[0] + (self.interval if same_period else 60):
                    return
            connection.execute('''INSERT INTO flightaware_spend_usage(token_hash, attempted_at, error)
                VALUES (?, ?, 'FlightAware usage check pending') ON CONFLICT(token_hash)
                DO UPDATE SET attempted_at=excluded.attempted_at, error=excluded.error''', (self.key, now))
        costs = []
        try:
            for start in (day, month):
                if self.request_allowed is not None and not self.request_allowed():
                    raise ValueError('usage check interrupted')
                iso = lambda stamp: datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec='seconds')
                query = urlencode(dict(start=iso(start), end=iso(now), all_keys='true'))
                request = Request('https://aeroapi.flightaware.com/aeroapi/account/usage?' + query,
                                  headers={'x-apikey': self.token, 'Accept': 'application/json', 'User-Agent': 'feederboard'})
                with urlopen(request, timeout=5) as response:
                    payload = json.load(response)
                if not isinstance(payload, dict) or 'total_cost' not in payload:
                    raise ValueError('missing total_cost')
                costs.append(usd_units(payload['total_cost']))
            if costs[0] > costs[1]:
                raise ValueError('inconsistent period costs')
        except (OSError, ValueError) as error:
            # Never expose a provider response, request headers, or arbitrary error text.
            detail = f'HTTP {error.code}' if isinstance(error, HTTPError) else type(error).__name__
            with connection:
                connection.execute('''UPDATE flightaware_spend_usage SET error=?
                    WHERE token_hash=? AND attempted_at=?''',
                    (f'FlightAware usage check failed: {detail}', self.key, now))
            return
        with connection:
            connection.execute('''UPDATE flightaware_spend_usage SET checked_at=?, day_start=?, month_start=?,
                day_cost=?, month_cost=?, error=NULL WHERE token_hash=? AND attempted_at=?''',
                (now, day, month, *costs, self.key, now))
            connection.execute('DELETE FROM flightaware_spend_reservations WHERE attempted_at < ?', (now - 86400 * 90,))

    def _status(self, now, request_cost=None):
        cost = self.request_cost if request_cost is None else request_cost
        day, month = period_starts(now)
        row = self._row()
        attempted, checked, saved_day, saved_month, day_cost, month_cost, error = row or (None,) * 7
        fresh = (checked is not None and (saved_day, saved_month) == (day, month)
                 and 0 <= now - checked < self.interval)
        pending = []
        for start in (day, month):
            cutoff = max(start, (checked or now) - REPORTING_LAG_SECONDS)
            pending.append(self.db._connection.execute('''SELECT COALESCE(SUM(cost), 0)
                FROM flightaware_spend_reservations WHERE attempted_at >= ?''', (cutoff,)).fetchone()[0])
        estimates = ((day_cost or 0) + pending[0], (month_cost or 0) + pending[1])
        reason = error or ('FlightAware usage not verified for current UTC periods' if not fresh else
                          MONTHLY_LIMIT_REACHED if estimates[1] + cost > self.monthly_limit else
                          DAILY_LIMIT_REACHED if estimates[0] + cost > self.daily_limit else None)
        money = lambda units: units / MICRODOLLARS if units is not None else None
        return dict(enabled=True, blocked=bool(reason), error=reason, checked_at=checked,
                    next_check_at=attempted + (self.interval if (saved_day, saved_month) == (day, month) else 60) if attempted is not None else None,
                    daily_limit_usd=money(self.daily_limit), monthly_limit_usd=money(self.monthly_limit),
                    daily_cost_usd=money(day_cost) if fresh else None,
                    monthly_cost_usd=money(month_cost) if fresh else None,
                    daily_estimated_usd=money(estimates[0]), monthly_estimated_usd=money(estimates[1]),
                    request_cost_usd=money(self.request_cost), timezone='UTC')

    def snapshot(self):
        return self._status(time.time())

    def reserve(self, request_cost_usd=None):
        """Persist the next one-page call's full cost before sending it."""
        cost = self.request_cost if request_cost_usd is None else usd_units(request_cost_usd)
        self.refresh()
        if self.request_allowed is not None and not self.request_allowed():
            return False
        now = time.time()
        with self.db._connection:
            self.db._connection.execute('BEGIN IMMEDIATE')
            if self._status(now, cost)['blocked']:
                return False
            self.db._connection.execute('''INSERT INTO flightaware_spend_reservations(attempted_at, cost)
                VALUES (?, ?)''', (now, cost))
        # Errors/timeouts keep their reservation: the provider may still bill them.
        return True

"""
The owner dashboard — both gyms' numbers in one place, read-only.

  GET /api/owner/dashboard/?branch=all|male|female   (the branch switch; see BRANCHES)

Every figure is counted from live records:
  new members      member accounts created in the month (accounts are made when a signup is approved)
  renewals         settled "Membership renewal" (online) and "Membership extension" (front desk) payments
  not renewed      memberships whose end date fell in the month and that are still ended
  renewal rate     renewals ÷ (renewals + not renewed)
  active (month end) memberships covering the last day of the month
  revenue          settled payments minus refunds, by kind
  visits / hours   check-ins and the minutes between check-in and check-out
  staff hours      clock-in / clock-out shifts (apps.staff.clock)
Forecasts (apps.owner.forecast) are statistics on the same monthly figures.
"""
from collections import defaultdict
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta
from django.db.models import Avg, Count, Q, Sum
from django.db.models.functions import ExtractHour, ExtractWeekDay, TruncMonth
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from apps.core.roles import IsOwner, STAFF_ROLES
from apps.core.sides import all_sides, using_side

from . import forecast as fc

HISTORY_MONTHS = 24
RENEWAL_PREFIXES = ('Membership renewal', 'Membership extension')
MONEY_TYPES = ('subscription', 'coaching', 'retail', 'recovery', 'topup')


def _months(today):
    """The last HISTORY_MONTHS months plus the current one, as first-of-month dates (oldest first)."""
    first = today.replace(day=1)
    return [first - relativedelta(months=HISTORY_MONTHS - i) for i in range(HISTORY_MONTHS + 1)]


def _key(d):
    return d.strftime('%Y-%m')


def _by_month(qs, field, agg):
    return {_key(r['m']): r['v'] or 0 for r in qs.annotate(m=TruncMonth(field)).values('m').annotate(v=agg) if r['m']}


def _renewals():
    from apps.payments.models import Transaction
    q = Q()
    for p in RENEWAL_PREFIXES:
        q |= Q(description__startswith=p)
    return Transaction.objects.filter(q, transaction_type='subscription', status='settled')


def _pct(new, old):
    return round((new - old) / old * 100, 1) if old else None


def _rate(renewed, lapsed):
    return round(renewed / (renewed + lapsed) * 100, 1) if (renewed + lapsed) else None


def monthly(today, months):
    from apps.accounts.models import User
    from apps.members.models import CheckIn, Membership
    from apps.payments.models import Transaction

    start = months[0]
    joins = _by_month(User.objects.filter(role='member', created_at__date__gte=start), 'created_at', Count('id'))
    renew = _by_month(_renewals().filter(created_at__date__gte=start), 'created_at', Count('id'))
    lapsed = _by_month(Membership.objects.filter(expiry_date__gte=start, expiry_date__lt=today), 'expiry_date', Count('id'))
    paid = Transaction.objects.filter(status='settled', created_at__date__gte=start)
    income = defaultdict(lambda: defaultdict(float))
    for r in (paid.exclude(transaction_type='refund').annotate(m=TruncMonth('created_at'))
              .values('m', 'transaction_type').annotate(v=Sum('amount'))):
        if r['m']:
            income[_key(r['m'])][r['transaction_type']] += float(r['v'] or 0)
    refunds = _by_month(paid.filter(transaction_type='refund'), 'created_at', Sum('amount'))
    visits = CheckIn.objects.filter(check_in_time__date__gte=start)
    n_visits = _by_month(visits, 'check_in_time', Count('id'))
    minutes = _by_month(visits.filter(duration_minutes__isnull=False), 'check_in_time', Sum('duration_minutes'))
    timed = _by_month(visits.filter(duration_minutes__isnull=False), 'check_in_time', Count('id'))

    rows = []
    for m in months:
        k = _key(m)
        end = min(m + relativedelta(months=1) - timedelta(days=1), today)
        by_type = {t: round(income[k].get(t, 0.0), 2) for t in MONEY_TYPES if income[k].get(t)}
        revenue = round(sum(income[k].values()) - abs(float(refunds.get(k, 0))), 2)
        r, lp = renew.get(k, 0), lapsed.get(k, 0)
        rows.append({
            'month': k, 'label': m.strftime('%b %Y'), 'short': m.strftime('%b'),
            'partial': m.year == today.year and m.month == today.month,
            'new_members': joins.get(k, 0),
            'renewals': r,
            'not_renewed': lp,
            'renewal_rate': _rate(r, lp),
            'active_end': Membership.objects.filter(start_date__lte=end, expiry_date__gte=end).count(),
            'revenue': revenue,
            'revenue_by_type': by_type,
            'visits': n_visits.get(k, 0),
            'hours_in_gym': round(minutes.get(k, 0) / 60, 1),
            'avg_visit_minutes': round(minutes.get(k, 0) / timed[k]) if timed.get(k) else None,
        })
    return rows


FORECAST_SERIES = ('new_members', 'renewals', 'not_renewed', 'revenue', 'visits', 'hours_in_gym')


def forecasts(rows, today):
    done = [r for r in rows if not r['partial']]
    out_months = [{'month': _key(today.replace(day=1) + relativedelta(months=i)),
                   'label': (today.replace(day=1) + relativedelta(months=i)).strftime('%b %Y'),
                   'short': (today.replace(day=1) + relativedelta(months=i)).strftime('%b')} for i in range(13)]
    methods, next_12 = {}, {}
    for s in FORECAST_SERIES:
        method, pts = fc.forecast([r[s] for r in done], horizon=13)
        methods[s] = method
        money = s in ('revenue', 'hours_in_gym')
        fmt = (lambda v: round(v, 2)) if money else (lambda v: round(v))
        for i, (v, lo, hi) in enumerate(pts):
            out_months[i][s] = {'value': fmt(v), 'low': fmt(lo), 'high': fmt(hi)}
        v, lo, hi = fc.total(pts[1:13])
        last_12 = sum(r[s] for r in done[-12:])
        next_12[s] = {'value': fmt(v), 'low': fmt(lo), 'high': fmt(hi), 'last_12': fmt(last_12),
                      'change_pct': _pct(v, last_12)}
    # The current month: what has happened so far, carried at its pace to the month's end and blended
    # with the forecast — never less than what has already happened.
    cur = rows[-1]
    days = (today.replace(day=1) + relativedelta(months=1) - timedelta(days=1)).day
    done_share = today.day / days
    for s in FORECAST_SERIES:
        f = out_months[0][s]
        so_far = cur[s]
        pace = so_far / done_share if done_share >= 0.25 else f['value']
        value = max(so_far, (f['value'] + pace) / 2)
        out_months[0][s] = {'value': round(value, 2) if isinstance(so_far, float) else round(value),
                            'low': max(so_far, f['low']), 'high': max(value, f['high']), 'so_far': so_far}
    for m in out_months:
        m['renewal_rate'] = _rate(m['renewals']['value'], m['not_renewed']['value'])
    next_12['renewal_rate'] = {'value': _rate(next_12['renewals']['value'], next_12['not_renewed']['value']),
                               'last_12': _rate(next_12['renewals']['last_12'], next_12['not_renewed']['last_12'])}
    visits = next_12['visits']['value']
    next_12['avg_visit_minutes'] = round(next_12['hours_in_gym']['value'] * 60 / visits) if visits else None
    return {
        'methods': methods,
        'history_months': len([r for r in done if any(r[s] for s in FORECAST_SERIES)]),
        'this_month': out_months[0],
        'months': out_months[1:],
        'next_12': next_12,
    }


def visit_patterns(now):
    from apps.members.models import CheckIn
    since = now - timedelta(days=90)
    qs = CheckIn.objects.filter(check_in_time__gte=since)
    by_hour = [0] * 24
    for r in qs.annotate(h=ExtractHour('check_in_time')).values('h').annotate(n=Count('id')):
        if r['h'] is not None:
            by_hour[r['h']] = r['n']
    by_day = [0] * 7                    # Sunday first (ExtractWeekDay: 1 = Sunday)
    for r in qs.annotate(d=ExtractWeekDay('check_in_time')).values('d').annotate(n=Count('id')):
        if r['d']:
            by_day[r['d'] - 1] = r['n']
    timed = qs.filter(duration_minutes__isnull=False)
    buckets = {'under_30': Q(duration_minutes__lt=30), '30_60': Q(duration_minutes__gte=30, duration_minutes__lt=60),
               '60_90': Q(duration_minutes__gte=60, duration_minutes__lt=90),
               '90_120': Q(duration_minutes__gte=90, duration_minutes__lt=120), 'over_120': Q(duration_minutes__gte=120)}
    agg = timed.aggregate(**{k: Count('id', filter=v) for k, v in buckets.items()})
    last30 = CheckIn.objects.filter(check_in_time__gte=now - timedelta(days=30), duration_minutes__isnull=False)
    prev30 = CheckIn.objects.filter(check_in_time__gte=now - timedelta(days=60), check_in_time__lt=now - timedelta(days=30),
                                    duration_minutes__isnull=False)
    a, b = last30.aggregate(v=Avg('duration_minutes'))['v'], prev30.aggregate(v=Avg('duration_minutes'))['v']
    return {
        'days': 90,
        'by_hour': by_hour,
        'by_weekday': by_day,
        'busiest_hour': max(range(24), key=lambda h: by_hour[h]) if any(by_hour) else None,
        'busiest_weekday': max(range(7), key=lambda d: by_day[d]) if any(by_day) else None,
        'duration_buckets': agg,
        'avg_visit_minutes_30d': round(a) if a else None,
        'avg_visit_minutes_prev_30d': round(b) if b else None,
        'in_gym_now': CheckIn.objects.filter(check_out_time__isnull=True, check_in_time__gte=now - timedelta(hours=12)).count(),
    }


def staff_section(now):
    from apps.accounts.models import User
    from apps.staff.clock import is_open_now, shift_minutes
    from apps.staff.models import StaffProfile, StaffShift

    local = timezone.localtime(now)
    month_start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    people = list(User.objects.filter(role__in=STAFF_ROLES, is_active=True).order_by('first_name', 'email'))
    profiles = {p.user_id: p for p in StaffProfile.objects.filter(user__in=people)}
    shifts = defaultdict(list)
    for s in StaffShift.objects.filter(user__in=people, clock_in__gte=month_start - timedelta(hours=16)):
        shifts[s.user_id].append(s)
    rows, on_shift, by_role, by_status = [], [], defaultdict(int), defaultdict(int)
    for u in people:
        p = profiles.get(u.id)
        mine = sorted(shifts.get(u.id, []), key=lambda s: s.clock_in)
        month = [s for s in mine if s.clock_in >= month_start]
        open_s = next((s for s in reversed(mine) if is_open_now(s, now)), None)
        st = p.status if p else 'active'
        by_role[u.role] += 1
        by_status[st] += 1
        row = {
            'id': u.id, 'name': u.get_full_name() or u.email, 'email': u.email, 'role': u.role,
            'role_label': u.get_role_display(), 'side': u.side, 'status': st,
            'shift': f'{p.shift_start:%H:%M}–{p.shift_end:%H:%M}' if p and p.shift_start and p.shift_end else None,
            'on_shift': bool(open_s), 'since': open_s.clock_in if open_s else None,
            'hours_month': round(sum(shift_minutes(s, now) for s in month) / 60, 1),
            'shifts_month': len(month),
            'late_days_month': sum(1 for s in month if s.late_minutes),
            'late_minutes_month': sum(s.late_minutes for s in month),
            'forgot_clock_out_month': sum(1 for s in month if s.auto_closed),
            'last_clock_in': mine[-1].clock_in if mine else None,
        }
        rows.append(row)
        if open_s:
            on_shift.append({k: row[k] for k in ('id', 'name', 'role_label', 'side', 'since')})
    return {
        'total': len(people),
        'active': by_status.get('active', 0),
        'by_role': dict(by_role),
        'by_status': dict(by_status),
        'coaches': by_role.get('trainer', 0),
        'nutritionists': by_role.get('nutritionist', 0),
        'on_shift_now': on_shift,
        'hours_month': round(sum(r['hours_month'] for r in rows), 1),
        'late_days_month': sum(r['late_days_month'] for r in rows),
        'people': rows,
    }


def same_days_last_month(today):
    """New members and revenue in last month's first `today.day` days — to compare a month in progress fairly."""
    from apps.accounts.models import User
    from apps.payments.models import Transaction
    start = today.replace(day=1) - relativedelta(months=1)
    end = start + timedelta(days=today.day)          # exclusive; relativedelta keeps short months in range
    end = min(end, today.replace(day=1))
    joins = User.objects.filter(role='member', created_at__date__gte=start, created_at__date__lt=end).count()
    paid = Transaction.objects.filter(status='settled', created_at__date__gte=start, created_at__date__lt=end)
    income = float(paid.exclude(transaction_type='refund').aggregate(v=Sum('amount'))['v'] or 0)
    refunds = abs(float(paid.filter(transaction_type='refund').aggregate(v=Sum('amount'))['v'] or 0))
    return joins, round(income - refunds, 2)


def kpis(rows, today, now):
    from apps.accounts.models import User
    from apps.members.models import Membership
    cur, prev = rows[-1], rows[-2]
    last3 = rows[-4:-1]
    renewed_3, lapsed_3 = sum(r['renewals'] for r in last3), sum(r['not_renewed'] for r in last3)
    year_rows = [r for r in rows if r['month'].startswith(str(today.year))]
    joins_before, revenue_before = same_days_last_month(today)
    return {
        'active_members': Membership.objects.filter(status__in=Membership.ENTRY_STATUSES, expiry_date__gt=today).count(),
        'members_total': User.objects.filter(role='member').count(),
        'new_this_month': cur['new_members'], 'new_last_month': prev['new_members'],
        'new_same_days_last_month': joins_before,
        'new_change_pct': _pct(cur['new_members'], joins_before),          # vs the same days of last month
        'renewals_this_month': cur['renewals'], 'not_renewed_this_month': cur['not_renewed'],
        'renewal_rate_3m': _rate(renewed_3, lapsed_3),
        'revenue_this_month': cur['revenue'], 'revenue_last_month': prev['revenue'],
        'revenue_same_days_last_month': revenue_before,
        'revenue_change_pct': _pct(cur['revenue'], revenue_before),
        'revenue_this_year': round(sum(r['revenue'] for r in year_rows), 2),
        'visits_this_month': cur['visits'],
        'hours_in_gym_this_month': cur['hours_in_gym'],
    }


def side_report(side, today, now, full=True):
    ctx = all_sides() if side == 'all' else using_side(side)
    with ctx:
        months = _months(today)
        rows = monthly(today, months)
        out = {'kpis': kpis(rows, today, now)}
        if full:
            out.update({'monthly': rows, 'forecast': forecasts(rows, today),
                        'visits': visit_patterns(now), 'staff': staff_section(now)})
        else:
            v = visit_patterns(now)
            st = staff_section(now)
            out['kpis'].update({'avg_visit_minutes_30d': v['avg_visit_minutes_30d'], 'in_gym_now': v['in_gym_now'],
                                'staff_total': st['total'], 'coaches': st['coaches'], 'on_shift_now': len(st['on_shift_now'])})
        return out


# The branches the owner can switch between. Today: the male and the female gym (apps.core.sides).
# When the gym grows to more branches, this list grows and the apps and websites follow it — they build
# the branch switch and the side-by-side comparison from it rather than knowing the branches themselves.
BRANCHES = [{'id': 'male', 'name': 'Male gym', 'name_ar': 'نادي الرجال'},
            {'id': 'female', 'name': 'Female gym', 'name_ar': 'نادي السيدات'}]


@api_view(['GET'])
@permission_classes([IsOwner])
def dashboard(request):
    """GET /api/owner/dashboard/?branch=all|<branch id> (?side= is the same thing)."""
    side = request.query_params.get('branch') or request.query_params.get('side') or 'all'
    if side not in (*[b['id'] for b in BRANCHES], 'all'):
        side = 'all'
    now = timezone.now()
    today = timezone.localdate()
    data = side_report(side, today, now)
    data['kpis'].update({'avg_visit_minutes_30d': data['visits']['avg_visit_minutes_30d'],
                         'in_gym_now': data['visits']['in_gym_now'], 'staff_total': data['staff']['total'],
                         'coaches': data['staff']['coaches'], 'on_shift_now': len(data['staff']['on_shift_now'])})
    if side == 'all':
        data['by_branch'] = {b['id']: side_report(b['id'], today, now, full=False)['kpis'] for b in BRANCHES}
    data.update({'branch': side, 'branches': BRANCHES, 'generated_at': now, 'currency': 'SAR', 'today': today})
    return Response(data)

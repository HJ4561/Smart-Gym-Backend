"""
Staff clock in / out — each staff member taps it in their own app or portal.

  GET  /api/staff/clock/              → my status (on shift since…, minutes today / this month, my shift)
  POST /api/staff/clock/              {action: 'in' | 'out', lat, lng, accuracy}
  GET  /api/staff/clock/location/     (admin) where the gym is and how close staff must be
  PUT  /api/staff/clock/location/     (admin) {lat, lng, radius_m} — or {clear: true}

Once an admin has set the gym's location, clocking only works within its radius (the phone's GPS accuracy
is allowed for, up to 100 m), so nobody clocks in from home. A shift left open is closed automatically
(after 12 h) when they next clock in. Lateness is measured against the shift start on their staff profile.
"""
import math
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from apps.admin_api.permissions import IsAdminUser
from apps.core.i18n import bi, pick
from apps.core.roles import IsStaffMember

from .models import StaffProfile, StaffShift

MAX_OPEN = timedelta(hours=16)       # an open shift older than this was forgotten
AUTO_CLOSE = timedelta(hours=12)     # …and counts as this long
LATE_GRACE_MIN = 10
DEFAULT_RADIUS_M = 150
MAX_ACCURACY_M = 100


def gym_location():
    from apps.admin_api.models import SystemSettings
    loc = (SystemSettings.get_solo().general or {}).get('clock_location')
    return loc if isinstance(loc, dict) and 'lat' in loc and 'lng' in loc else None


def distance_m(lat1, lng1, lat2, lng2):
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)))


def shift_minutes(shift, now=None):
    """Worked minutes: closed shifts as recorded, an open one so far (a forgotten one capped)."""
    if shift.clock_out:
        return shift.minutes or 0
    now = now or timezone.now()
    return round(min(now - shift.clock_in, AUTO_CLOSE).total_seconds() / 60)


def is_open_now(shift, now=None):
    return shift.clock_out is None and (now or timezone.now()) - shift.clock_in < MAX_OPEN


def _close(shift, at, auto=False):
    shift.clock_out = at
    shift.minutes = max(0, round((at - shift.clock_in).total_seconds() / 60))
    shift.auto_closed = auto
    shift.save(update_fields=['clock_out', 'minutes', 'auto_closed'])


def _late_minutes(user, now):
    """Minutes after their shift start, for the first clock-in of the day (0 if no shift time is set)."""
    profile = StaffProfile.objects.filter(user=user).first()
    if not profile or not profile.shift_start:
        return 0
    local = timezone.localtime(now)
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    if StaffShift.objects.filter(user=user, clock_in__gte=day_start).exists():
        return 0
    start = local.replace(hour=profile.shift_start.hour, minute=profile.shift_start.minute, second=0, microsecond=0)
    overnight = profile.shift_end and profile.shift_end < profile.shift_start
    if overnight and profile.shift_end and local.time() < profile.shift_end:
        return 0                                   # the end of last night's shift
    late = (local - start).total_seconds() / 60
    return round(late) if late > LATE_GRACE_MIN else 0


def status_of(user):
    now = timezone.now()
    local = timezone.localtime(now)
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    shifts = list(StaffShift.objects.filter(user=user, clock_in__gte=month_start - timedelta(hours=16)))
    open_shift = next((s for s in shifts if is_open_now(s, now)), None)
    month = sum(shift_minutes(s, now) for s in shifts if s.clock_in >= month_start)
    today = sum(shift_minutes(s, now) for s in shifts if s.clock_in >= day_start)
    profile = StaffProfile.objects.filter(user=user).first()
    loc = gym_location()
    return {
        'on_shift': bool(open_shift),
        'since': open_shift.clock_in if open_shift else None,
        'today_minutes': today,
        'month_minutes': month,
        'shift_start': profile.shift_start.strftime('%H:%M') if profile and profile.shift_start else None,
        'shift_end': profile.shift_end.strftime('%H:%M') if profile and profile.shift_end else None,
        'location_required': bool(loc),
        'radius_m': loc.get('radius_m') if loc else None,
        'recent': [{'clock_in': s.clock_in, 'clock_out': s.clock_out, 'minutes': shift_minutes(s, now),
                    'auto_closed': s.auto_closed, 'late_minutes': s.late_minutes} for s in shifts[:10]],
    }


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


@api_view(['GET', 'POST'])
@permission_classes([IsStaffMember])
def clock(request):
    user = request.user
    if request.method == 'GET':
        return Response(status_of(user))

    action = request.data.get('action')
    if action not in ('in', 'out'):
        return Response({'detail': 'Choose clock in or clock out.'}, status=status.HTTP_400_BAD_REQUEST)
    dist = None
    loc = gym_location()
    if loc:
        lat, lng = _num(request.data.get('lat')), _num(request.data.get('lng'))
        if lat is None or lng is None:
            return Response({'detail': 'Turn on location so the app can check that you are at the gym.',
                             'code': 'location_needed'}, status=status.HTTP_400_BAD_REQUEST)
        dist = distance_m(lat, lng, loc['lat'], loc['lng'])
        allowance = min(max(_num(request.data.get('accuracy')) or 0, 0), MAX_ACCURACY_M)
        if dist > (loc.get('radius_m') or DEFAULT_RADIUS_M) + allowance:
            return Response({'detail': pick(bi(f'You are about {dist} m from the gym. Clock in and out at the gym.',
                                               f'أنت على بُعد {dist} م تقريبًا من النادي. سجّل الحضور والانصراف من النادي.')),
                             'code': 'too_far', 'distance_m': dist}, status=status.HTTP_400_BAD_REQUEST)

    now = timezone.now()
    with transaction.atomic():
        open_shift = (StaffShift.objects.select_for_update()
                      .filter(user=user, clock_out__isnull=True).order_by('-clock_in').first())
        if action == 'in':
            if open_shift and is_open_now(open_shift, now):
                return Response({'detail': 'You are already clocked in.'}, status=status.HTTP_400_BAD_REQUEST)
            if open_shift:                                   # forgot to clock out last time
                _close(open_shift, open_shift.clock_in + AUTO_CLOSE, auto=True)
            StaffShift.objects.create(user=user, clock_in=now, in_distance_m=dist, late_minutes=_late_minutes(user, now))
        else:
            if not open_shift or not is_open_now(open_shift, now):
                if open_shift:
                    _close(open_shift, open_shift.clock_in + AUTO_CLOSE, auto=True)
                return Response({'detail': 'You are not clocked in.'}, status=status.HTTP_400_BAD_REQUEST)
            open_shift.out_distance_m = dist
            open_shift.save(update_fields=['out_distance_m'])
            _close(open_shift, now)
    return Response(status_of(user), status=status.HTTP_201_CREATED if action == 'in' else status.HTTP_200_OK)


@api_view(['GET', 'PUT'])
@permission_classes([IsAdminUser])
def clock_location(request):
    from apps.admin_api.models import SystemSettings
    s = SystemSettings.get_solo()
    general = dict(s.general or {})
    if request.method == 'PUT':
        if request.data.get('clear'):
            general.pop('clock_location', None)
        else:
            lat, lng = _num(request.data.get('lat')), _num(request.data.get('lng'))
            radius = _num(request.data.get('radius_m')) or DEFAULT_RADIUS_M
            if lat is None or lng is None or not (-90 <= lat <= 90) or not (-180 <= lng <= 180):
                return Response({'detail': 'Give the gym location as latitude and longitude.'},
                                status=status.HTTP_400_BAD_REQUEST)
            if not (30 <= radius <= 2000):
                return Response({'detail': 'The distance must be between 30 and 2000 metres.'},
                                status=status.HTTP_400_BAD_REQUEST)
            general['clock_location'] = {'lat': round(lat, 6), 'lng': round(lng, 6), 'radius_m': round(radius)}
        s.general = general
        s.updated_by = request.user
        s.save(update_fields=['general', 'updated_by', 'updated_at'])
    loc = general.get('clock_location')
    return Response({'set': bool(loc), **(loc or {}), 'default_radius_m': DEFAULT_RADIUS_M})

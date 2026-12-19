"""Compares two hardware snapshots: what stayed the same, what changed, what was added or removed.

Rules that keep the result honest:
- A part that could not be read in either scan is "not checked". We never call it unchanged.
- Serial numbers are compared as fingerprints (see identifiers.hash_serial).
- If a serial could be read in only one of the two scans, we fall back to model and size,
  so a missing serial does not cause a false alarm.
- A part with the same serial in both scans can still have been worked on (repaired and put
  back). That cannot be seen from its identity, so we also look at its condition. When the
  condition changed in a way normal use cannot explain, the part is "serviced": same part,
  with signs it was worked on. This is evidence, not proof, and some repairs leave no sign.
"""
from datetime import datetime, timezone

# A battery that has just been fitted should not already have hundreds of charge cycles.
# TODO: this is our own cut-off. Replace this note with where the number comes from.
NEW_BATTERY_CYCLE_LIMIT = 100

# Battery capacity only goes down with use. A rise of this share of the design capacity,
# with the same battery, points to new cells. Small rises happen after a recalibration.
# TODO: this is our own cut-off. Replace this note with where the number comes from.
BATTERY_CAPACITY_RISE = 0.10

# A drive cannot run longer than the laptop it sits in. We allow some slack, because the
# drive counts in whole hours and Windows' start/stop log is not exact.
# TODO: our own cut-offs. Replace this note with where the numbers come from.
DRIVE_HOURS_SLACK = 1.10       # 10% more than the laptop's time switched on
DRIVE_HOURS_MARGIN = 2         # plus 2 hours

LIMITS = (
    'This check cannot see keyboard, hinge, charging-port or screen-cable work, '
    'and it cannot tell whether a repair was needed. A part that was repaired and put back '
    'is only flagged when the repair left a sign we can read (for example reset counters).'
)


def _match(before, after, strong, weak):
    """Pairs up the same part in both scans.

    strong(item) is the serial fingerprint (or None), weak(item) is a tuple such as
    (model, size). Returns (pairs, removed, added). Each pair is (before, after, note).
    """
    left = list(before)
    right = list(after)
    pairs = []

    for b in list(left):                                   # 1. same serial = same part
        if strong(b) is None:
            continue
        a = next((x for x in right if strong(x) == strong(b)), None)
        if a is not None:
            pairs.append((b, a, ''))
            left.remove(b)
            right.remove(a)

    for b in list(left):                                   # 2. no serial in one scan
        a = next(
            (x for x in right
             if weak(x) == weak(b) and (strong(x) is None or strong(b) is None)),
            None,
        )
        if a is not None:
            note = '' if strong(a) is None and strong(b) is None else 'Serial number could not be read in one of the scans.'
            pairs.append((b, a, note))
            left.remove(b)
            right.remove(a)

    return pairs, left, right


def _items(pairs, removed, added, label, service_signs=lambda b, a: None):
    """service_signs(before, after) returns a sentence when a matched part shows signs of work."""
    items = []
    for b, a, note in pairs:
        sign = service_signs(b, a)
        if sign:
            items.append({'state': 'serviced', 'label': label(b), 'detail': ' '.join(filter(None, [sign, note]))})
        else:
            items.append({'state': 'unchanged', 'label': label(b), 'detail': note})
    items += [{'state': 'removed', 'label': label(b), 'detail': 'Present in the first scan only.'} for b in removed]
    items += [{'state': 'added', 'label': label(a), 'detail': 'Present in the second scan only.'} for a in added]
    return items


def _result(name, items, notes=None):
    removed = sum(1 for i in items if i['state'] == 'removed')
    added = sum(1 for i in items if i['state'] == 'added')
    serviced = sum(1 for i in items if i['state'] == 'serviced')
    parts = []
    if removed or added:
        parts.append(f'{removed} removed, {added} added.')
    if serviced:
        parts.append(f'{serviced} kept, but with signs it was worked on.')
    if removed or added:
        status = 'changed'
    elif serviced:
        status = 'serviced'
    else:
        status = 'unchanged'
    summary = ' '.join(parts) or 'No change.'
    return {
        'component': name,
        'status': status,
        'summary': summary,
        'items': items,
        'notes': notes or [],
    }


def _not_checked(name, reason):
    return {'component': name, 'status': 'not_checked', 'summary': reason, 'items': [], 'notes': []}


def _both(name, before, after):
    """None if both scans have this part, otherwise the "not checked" result."""
    if before is None or after is None:
        which = 'either scan' if before is None and after is None else (
            'the first scan' if before is None else 'the second scan')
        return _not_checked(name, f'Could not be read in {which}, so we cannot say whether it changed.')
    return None

def disk_label(d):
    size = f'{d["size_gb"]} GB' if d.get('size_gb') else 'size unknown'
    return f'{d["model"]} ({d["media_type"] or "type unknown"}, {size})'


def ram_label(r):
    size = f'{r["capacity_gb"]} GB' if r.get('capacity_gb') else 'size unknown'
    part = r['part_number'] or 'part number unknown'
    return f'{size} {part} (slot {r["slot"] or "?"})'


def display_label(s):
    year = f' ({s["year"]})' if s.get('year') else ''
    return f'{s["manufacturer"]} {s["product_code"]}{year}'.strip() or 'Screen'

def _utc(text):
    """A time from a snapshot or the power log. Times without a zone are UTC."""
    moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def laptop_on_hours(power_log, start, end):
    """The most hours the laptop can have been switched on between two scan times.

    Uses Windows' start, wake and shut-down events. A sleep we cannot see counts as "on",
    so the result can be too high but never too low: that keeps the drive check from
    raising false alarms. Returns None when we cannot tell (no log, or the log no longer
    goes back to the first scan).
    """
    if not power_log or not start or not end or not power_log.get('oldest'):
        return None
    try:
        start, end = _utc(start), _utc(end)
        if _utc(power_log['oldest']) > start:
            return None
        events = sorted(
            (_utc(e['time']), e['kind']) for e in power_log.get('events', [])
        )
    except (KeyError, TypeError, ValueError):
        return None
    if end <= start:
        return None

    seconds = 0.0
    on, last = True, start            # the laptop was on while the first scan ran
    for moment, kind in events:
        if moment <= start or moment >= end:
            continue
        if on:
            seconds += (moment - last).total_seconds()
        on, last = kind == 'on', moment
    if on:
        seconds += (end - last).total_seconds()   # and on while the second scan ran
    return seconds / 3600


def drive_service_signs(before, after, on_hours):
    """A sentence when the same drive (same serial) shows signs of work, else None."""
    if not before.get('serial_hash') or before.get('serial_hash') != after.get('serial_hash'):
        return None   # only judge a drive we are sure is the same one
    hours_before, hours_after = before.get('power_on_hours'), after.get('power_on_hours')
    if hours_before is None or hours_after is None:
        return None
    if hours_after < hours_before:
        return (f'Same drive, but its power-on hours went down ({hours_before} to {hours_after}). '
                'The drive\'s own counters were reset, which does not happen in normal use.')
    if on_hours is None:
        return None
    ran = hours_after - hours_before
    if ran > on_hours * DRIVE_HOURS_SLACK + DRIVE_HOURS_MARGIN:
        return (f'Same drive, but it ran for {ran} hours between the scans while this laptop was '
                f'switched on for at most {on_hours:.0f} hours. It was powered in another machine, '
                'for example a technician\'s test bench.')
    return None


def compare_disks(before, after, on_hours=None):
    """on_hours: the most hours the laptop was switched on between the scans (None = unknown)."""
    name = 'Storage drive'
    missing = _both(name, before, after)
    if missing:
        return missing

    pairs, removed, added = _match(
        before, after,
        strong=lambda d: d.get('serial_hash'),
        weak=lambda d: (d['model'], d.get('size_gb')),
    )
    notes = []
    hours_read = any(
        b.get('serial_hash') and b.get('power_on_hours') is not None and a.get('power_on_hours') is not None
        for b, a, _note in pairs
    )
    if hours_read and on_hours is None:
        notes.append(
            'We could not tell how long the laptop was switched on between the scans, so we could '
            'not check whether a drive was powered in another machine.')
    elif not hours_read and pairs:
        notes.append(
            'Drive power-on hours could not be read in both scans (run as administrator), so we '
            'could not check whether a kept drive was worked on.')
    items = _items(pairs, removed, added, disk_label,
                   service_signs=lambda b, a: drive_service_signs(b, a, on_hours))
    return _result(name, items, notes)


def compare_ram(before, after):
    name = 'Memory (RAM)'
    missing = _both(name, before, after)
    if missing:
        return missing

    def label(r):
        size = f'{r["capacity_gb"]} GB' if r.get('capacity_gb') else 'size unknown'
        part = r['part_number'] or 'part number unknown'
        return f'{size} {part} (slot {r["slot"] or "?"})'

    pairs, removed, added = _match(
        before, after,
        strong=lambda r: r.get('serial_hash'),
        weak=lambda r: (r['part_number'], r.get('capacity_gb'), r['slot']),
    )
    total_before = sum(r.get('capacity_gb') or 0 for r in before)
    total_after = sum(r.get('capacity_gb') or 0 for r in after)
    notes = []
    if total_after < total_before:
        notes.append(
            f'Total memory went down ({total_before} GB to {total_after} GB). '
            'A good part may have been swapped for a smaller one.'
        )
    elif total_after > total_before:
        notes.append(f'Total memory went up ({total_before} GB to {total_after} GB).')
    return _result(name, _items(pairs, removed, added, ram_label), notes)


def compare_battery(before, after):
    name = 'Battery'
    missing = _both(name, before, after)
    if missing:
        return missing

    cycles_before, cycles_after = before.get('cycle_count'), after.get('cycle_count')
    cycles_dropped = (
        cycles_before is not None and cycles_after is not None and cycles_after < cycles_before
    )

    same_serial = bool(before.get('serial_hash')) and before.get('serial_hash') == after.get('serial_hash')
    replaced = None   # None = we cannot tell
    if before.get('serial_hash') and after.get('serial_hash'):
        replaced = not same_serial
    else:
        for field in ('manufacturer', 'manufacture_date', 'design_capacity'):
            if before.get(field) and after.get(field) and before[field] != after[field]:
                replaced = True
                break
    if cycles_dropped and not same_serial:
        replaced = True   # without a matching serial, a lower count means a different battery

    label = after.get('name') or before.get('name') or 'Battery'
    detail = []
    if cycles_before is not None and cycles_after is not None:
        detail.append(f'Charge cycles: {cycles_before} then {cycles_after}.')
    notes = []

    if replaced is None:
        return _not_checked(
            name, 'This battery does not report a serial number, so we cannot tell whether it was replaced.')

    # A reset count often reads 0, which the scan saves as "not reported" (some laptops
    # write 0 when they do not track cycles). For the same battery, a real count before and
    # none after is far more likely a reset than a laptop that stopped counting.
    cycles_maybe_reset = same_serial and bool(cycles_before) and cycles_after is None

    if not replaced:
        signs = battery_service_signs(before, after, cycles_dropped, cycles_maybe_reset)
        if signs:
            return {
                'component': name,
                'status': 'serviced',
                'summary': 'Same battery, but with signs it was worked on.',
                'items': [{'state': 'serviced', 'label': label, 'detail': ' '.join(detail + signs)}],
                'notes': ['A battery is usually repaired by fitting new cells in the old case '
                          '("recelling"). The case keeps its serial number, so this is the only way to see it.'],
            }

    if replaced:
        if cycles_dropped and before.get('serial_hash') and after.get('serial_hash'):
            detail.append('The cycle count went down, which only happens with a different battery.')
        elif cycles_dropped:
            detail.append('The cycle count went down. Without a serial number we cannot tell a '
                          'different battery from the same battery rebuilt with new cells.')
        if cycles_after is not None and cycles_after >= NEW_BATTERY_CYCLE_LIMIT:
            notes.append(
                f'The battery in the second scan has already been through {cycles_after} charge '
                'cycles, so it is not a new battery.'
            )
        state = 'changed'
        summary = 'The battery is a different one.'
    else:
        state = 'unchanged'
        summary = 'No change.'
    return {
        'component': name,
        'status': 'changed' if replaced else 'unchanged',
        'summary': summary,
        'items': [{'state': state, 'label': label, 'detail': ' '.join(detail)}],
        'notes': notes,
    }


def battery_service_signs(before, after, cycles_dropped, cycles_maybe_reset=False):
    """Sentences explaining why the same battery looks worked on. Empty list = no signs."""
    signs = []
    if cycles_maybe_reset:
        signs.append(f'It had {before["cycle_count"]} charge cycles in the first scan, but now reports '
                     'none (0 or missing). This is most likely a reset of the battery\'s controller, '
                     'which happens when it is rebuilt or refurbished.')
    if cycles_dropped:
        signs.append('Its charge-cycle count went down. The count is only reset when the '
                     'battery\'s controller is reset, which happens when it is rebuilt or refurbished.')
    full_before, full_after = before.get('full_charge_capacity'), after.get('full_charge_capacity')
    design = after.get('design_capacity') or before.get('design_capacity') or full_before
    if full_before and full_after and design and full_after - full_before >= design * BATTERY_CAPACITY_RISE:
        signs.append(f'It now holds {full_after} mWh when full, up from {full_before} mWh. '
                     'Capacity only goes down with use, so this points to new cells.')
    return signs


def compare_display(before, after):
    name = 'Screen'
    missing = _both(name, before, after)
    if missing:
        return missing

    def label(s):
        year = f' ({s["year"]})' if s.get('year') else ''
        return f'{s["manufacturer"]} {s["product_code"]}{year}'.strip() or 'Screen'

    pairs, removed, added = _match(
        before, after,
        strong=lambda s: s.get('serial_hash'),
        weak=lambda s: (s['manufacturer'], s['product_code'], s.get('year')),
    )
    notes = []
    if removed or added:
        notes.append('Disconnect any external screens before both scans, or they will show up as changes.')
    return _result(name, _items(pairs, removed, added, display_label), notes)


def compare_windows(before, after):
    name = 'Windows install'
    missing = _both(name, before, after)
    if missing:
        return missing
    first, second = before.get('install_date'), after.get('install_date')
    if not first or not second:
        return _not_checked(name, 'Windows did not give us the install date, so we cannot tell.')
    notes = []
    if before.get('build') and after.get('build') and before['build'] != after['build']:
        notes.append(f'Windows was updated (build {before["build"]} to {after["build"]}). This is normal.')
    if first != second:
        return {
            'component': name, 'status': 'changed',
            'summary': 'Windows was installed again between the scans.',
            'items': [{'state': 'changed', 'label': 'Windows', 'detail': f'Install date: {first} then {second}.'}],
            'notes': notes,
        }
    return {
        'component': name, 'status': 'unchanged', 'summary': 'No change.',
        'items': [{'state': 'unchanged', 'label': 'Windows', 'detail': f'Installed {first}.'}],
        'notes': notes,
    }


def compare(before, after):
    """before and after are snapshot data dictionaries (see identifiers.collect_snapshot)."""
    on_hours = laptop_on_hours(after.get('power_log'), before.get('taken_at'), after.get('taken_at'))
    components = [
        compare_disks(before.get('disks'), after.get('disks'), on_hours),
        compare_ram(before.get('ram'), after.get('ram')),
        compare_battery(before.get('battery'), after.get('battery')),
        compare_display(before.get('display'), after.get('display')),
        compare_windows(before.get('windows'), after.get('windows')),
    ]
    return {
        'components': components,
        'changed': [c['component'] for c in components if c['status'] == 'changed'],
        'serviced': [c['component'] for c in components if c['status'] == 'serviced'],
        'not_checked': [c['component'] for c in components if c['status'] == 'not_checked'],
        'limits': LIMITS,
    }

def _read(name, items):
    """One part of a single scan that was read. items can be empty (for example, no screen found)."""
    return {'component': name, 'status': 'read', 'items': items}


def _not_read(name):
    return {'component': name, 'status': 'not_checked', 'items': []}


def _list_part(name, found, label):
    if found is None:
        return _not_read(name)
    return _read(name, [{'label': label(x), 'detail': ''} for x in found])


def describe_snapshot(data):
    """What one scan found, in plain words, in the same order as compare().

    No serial fingerprints, so it is safe to show. A part that could not be read in this scan
    is "not_checked". We never show it as an empty list of parts.
    """
    battery = data.get('battery')
    windows = data.get('windows')

    if battery is None:
        battery_part = _not_read('Battery')
    else:
        detail = []
        if battery.get('cycle_count') is not None:
            detail.append(f'{battery["cycle_count"]} charge cycles.')
        if battery.get('manufacture_date'):
            detail.append(f'Made {battery["manufacture_date"]}.')
        battery_part = _read('Battery', [
            {'label': battery.get('name') or 'Battery', 'detail': ' '.join(detail)}])

    if windows is None or not windows.get('install_date'):
        windows_part = _not_read('Windows install')
    else:
        detail = f'Installed {windows["install_date"]}.'
        if windows.get('build'):
            detail += f' Build {windows["build"]}.'
        windows_part = _read('Windows install', [{'label': 'Windows', 'detail': detail}])

    return [
        _list_part('Storage drive', data.get('disks'), disk_label),
        _list_part('Memory (RAM)', data.get('ram'), ram_label),
        battery_part,
        _list_part('Screen', data.get('display'), display_label),
        windows_part,
    ]
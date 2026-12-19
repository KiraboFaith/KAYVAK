import copy

from django.test import SimpleTestCase

from .comparison import compare, describe_snapshot, laptop_on_hours


def laptop():
    """A snapshot of a laptop, shaped like identifiers.collect_snapshot builds."""
    return {
        'disks': [
            {'model': 'TOSHIBA MQ04ABF100', 'media_type': 'HDD', 'size_gb': 1000, 'serial_hash': 'aaaa'},
            {'model': 'BC511 NVMe', 'media_type': 'SSD', 'size_gb': 256, 'serial_hash': 'bbbb'},
        ],
        'ram': [
            {'slot': 'DIMM A', 'manufacturer': 'Samsung', 'part_number': 'M471', 'capacity_gb': 8, 'serial_hash': 'r1'},
            {'slot': 'DIMM B', 'manufacturer': 'Samsung', 'part_number': 'M471', 'capacity_gb': 8, 'serial_hash': 'r2'},
        ],
        'battery': {'name': 'DELL 1234', 'manufacturer': 'SMP', 'manufacture_date': '2021-05-03',
                    'design_capacity': 42000, 'cycle_count': 412, 'serial_hash': 'bat1'},
        'display': [{'manufacturer': 'AUO', 'product_code': '2B6D', 'year': 2020, 'serial_hash': None}],
        'windows': {'install_date': '2026-01-15T09:30:12', 'version': '10.0.26100', 'build': '26100'},
    }


def statuses(result):
    return {c['component']: c['status'] for c in result['components']}


class NothingChangedTests(SimpleTestCase):
    def test_the_same_laptop_twice_flags_nothing(self):
        result = compare(laptop(), laptop())
        self.assertEqual(result['changed'], [])
        self.assertEqual(result['not_checked'], [])

    def test_normal_use_between_scans_is_not_a_change(self):
        after = laptop()
        after['battery']['cycle_count'] = 415            # the laptop was charged a few times
        after['windows']['build'] = '26200'              # Windows updated
        result = compare(laptop(), after)
        self.assertEqual(result['changed'], [])


class SwapOnePartTests(SimpleTestCase):
    """The "done when" of Step 3: swap one part and only that part is flagged."""

    def test_swapping_a_ram_stick_flags_only_the_ram(self):
        after = laptop()
        after['ram'][1] = {'slot': 'DIMM B', 'manufacturer': 'Kingston', 'part_number': 'KVR',
                           'capacity_gb': 4, 'serial_hash': 'r9'}
        result = compare(laptop(), after)
        self.assertEqual(result['changed'], ['Memory (RAM)'])
        ram = next(c for c in result['components'] if c['component'] == 'Memory (RAM)')
        self.assertEqual(sorted(i['state'] for i in ram['items']), ['added', 'removed', 'unchanged'])
        self.assertIn('went down', ram['notes'][0])      # 16 GB to 12 GB

    def test_swapping_a_drive_flags_only_the_drive(self):
        after = laptop()
        after['disks'][1] = {'model': 'WD Blue SN570', 'media_type': 'SSD', 'size_gb': 500, 'serial_hash': 'cccc'}
        self.assertEqual(compare(laptop(), after)['changed'], ['Storage drive'])

    def test_a_new_battery_is_caught_by_its_serial_and_its_cycle_count(self):
        after = laptop()
        after['battery'] = dict(after['battery'], serial_hash='bat2', cycle_count=3)
        result = compare(laptop(), after)
        self.assertEqual(result['changed'], ['Battery'])

    def test_a_battery_called_new_but_with_many_cycles_is_called_out(self):
        after = laptop()
        after['battery'] = dict(after['battery'], serial_hash='bat2', cycle_count=350)
        battery = next(c for c in compare(laptop(), after)['components'] if c['component'] == 'Battery')
        self.assertEqual(battery['status'], 'changed')
        self.assertIn('350 charge cycles', battery['notes'][0])

    def test_battery_without_serial_is_caught_when_cycles_drop(self):
        before, after = laptop(), laptop()
        before['battery']['serial_hash'] = after['battery']['serial_hash'] = None
        after['battery']['cycle_count'] = 2
        self.assertEqual(compare(before, after)['changed'], ['Battery'])

    def test_battery_without_serial_and_rising_cycles_cannot_be_judged(self):
        before, after = laptop(), laptop()
        before['battery']['serial_hash'] = after['battery']['serial_hash'] = None
        after['battery']['cycle_count'] = 420
        result = compare(before, after)
        self.assertEqual(statuses(result)['Battery'], 'not_checked')

    def test_reinstalling_windows_flags_only_windows(self):
        after = laptop()
        after['windows']['install_date'] = '2026-11-08T14:00:00'
        self.assertEqual(compare(laptop(), after)['changed'], ['Windows install'])

    def test_a_replaced_screen_is_caught(self):
        after = laptop()
        after['display'] = [{'manufacturer': 'BOE', 'product_code': '0A1C', 'year': 2024, 'serial_hash': None}]
        self.assertEqual(compare(laptop(), after)['changed'], ['Screen'])


class HonestyTests(SimpleTestCase):
    def test_a_part_that_could_not_be_read_is_not_called_unchanged(self):
        after = laptop()
        after['ram'] = None
        result = compare(laptop(), after)
        self.assertEqual(statuses(result)['Memory (RAM)'], 'not_checked')
        self.assertEqual(result['changed'], [])
        self.assertEqual(result['not_checked'], ['Memory (RAM)'])

    def test_a_serial_readable_in_only_one_scan_is_not_a_false_alarm(self):
        after = laptop()
        after['disks'][0]['serial_hash'] = None          # e.g. second scan was not run as administrator
        result = compare(laptop(), after)
        self.assertEqual(result['changed'], [])
        drive = next(c for c in result['components'] if c['component'] == 'Storage drive')
        self.assertTrue(any('Serial number could not be read' in i['detail'] for i in drive['items']))

    def test_two_identical_sticks_without_serials_still_match(self):
        before = laptop()
        for stick in before['ram']:
            stick['serial_hash'] = None
            stick['slot'] = 'DIMM A'
        after = copy.deepcopy(before)
        self.assertEqual(compare(before, after)['changed'], [])

    def test_the_limits_are_always_stated(self):
        self.assertIn('keyboard', compare(laptop(), laptop())['limits'])

    def test_snapshots_from_before_a_part_existed_do_not_crash(self):
        result = compare({}, {})
        self.assertEqual(len(result['not_checked']), 5)
        
def component(result, name):
    return next(c for c in result['components'] if c['component'] == name)


def power_log(*events, oldest='2026-11-01T00:00:00'):
    return {'oldest': oldest, 'events': [{'time': t, 'kind': k} for t, k in events]}


def scans_a_day_apart(on_events=()):
    """Before scan at 09:00 on 1 Dec, after scan at 09:00 on 2 Dec (24 hours later)."""
    before, after = laptop(), laptop()
    before['taken_at'] = '2026-12-01T09:00:00+00:00'
    after['taken_at'] = '2026-12-02T09:00:00+00:00'
    after['power_log'] = power_log(*on_events)
    for disk in before['disks']:
        disk['power_on_hours'] = 1000
    for disk in after['disks']:
        disk['power_on_hours'] = 1000
    return before, after


class LaptopOnHoursTests(SimpleTestCase):
    START, END = '2026-12-01T09:00:00+00:00', '2026-12-02T09:00:00+00:00'

    def test_switched_off_overnight(self):
        log = power_log(('2026-12-01T17:00:00', 'off'), ('2026-12-02T08:00:00', 'on'))
        self.assertAlmostEqual(laptop_on_hours(log, self.START, self.END), 9)

    def test_never_switched_off_counts_the_whole_time(self):
        self.assertAlmostEqual(laptop_on_hours(power_log(), self.START, self.END), 24)

    def test_events_outside_the_scans_are_ignored(self):
        log = power_log(('2026-11-30T17:00:00', 'off'), ('2026-12-03T08:00:00', 'off'))
        self.assertAlmostEqual(laptop_on_hours(log, self.START, self.END), 24)

    def test_a_log_that_does_not_reach_back_to_the_first_scan_gives_none(self):
        log = power_log(oldest='2026-12-01T12:00:00')
        self.assertIsNone(laptop_on_hours(log, self.START, self.END))

    def test_no_log_gives_none(self):
        self.assertIsNone(laptop_on_hours(None, self.START, self.END))
        self.assertIsNone(laptop_on_hours({'oldest': 'not a date', 'events': []}, self.START, self.END))


class ServicedDriveTests(SimpleTestCase):
    """A drive taken out, worked on and put back keeps its serial, so we look at its hours."""

    def test_normal_use_is_not_service(self):
        before, after = scans_a_day_apart()
        after['disks'][0]['power_on_hours'] = 1020       # 20 of the 24 hours
        result = compare(before, after)
        self.assertEqual(result['changed'], [])
        self.assertEqual(result['serviced'], [])

    def test_a_drive_that_ran_while_the_laptop_was_off_is_serviced(self):
        before, after = scans_a_day_apart([('2026-12-01T09:30:00', 'off'), ('2026-12-02T08:30:00', 'on')])
        after['disks'][0]['power_on_hours'] = 1015       # laptop was on for about 1 hour
        result = compare(before, after)
        self.assertEqual(result['serviced'], ['Storage drive'])
        self.assertEqual(result['changed'], [])
        drive = component(result, 'Storage drive')
        states = sorted(i['state'] for i in drive['items'])
        self.assertEqual(states, ['serviced', 'unchanged'])
        self.assertIn('another machine', next(i['detail'] for i in drive['items'] if i['state'] == 'serviced'))

    def test_power_on_hours_going_down_is_serviced_even_without_a_power_log(self):
        before, after = scans_a_day_apart()
        del after['power_log']
        after['disks'][1]['power_on_hours'] = 3
        result = compare(before, after)
        self.assertEqual(result['serviced'], ['Storage drive'])
        self.assertIn('went down', component(result, 'Storage drive')['items'][1]['detail'])

    def test_no_power_log_means_the_hours_check_is_skipped_and_said_so(self):
        before, after = scans_a_day_apart()
        del after['power_log']
        after['disks'][0]['power_on_hours'] = 1500
        result = compare(before, after)
        self.assertEqual(result['serviced'], [])
        self.assertIn('could not tell how long', component(result, 'Storage drive')['notes'][0])

    def test_a_drive_matched_without_a_serial_is_not_judged(self):
        before, after = scans_a_day_apart([('2026-12-01T09:30:00', 'off')])
        before['disks'][0]['serial_hash'] = after['disks'][0]['serial_hash'] = None
        after['disks'][0]['power_on_hours'] = 1500
        self.assertEqual(compare(before, after)['serviced'], [])

    def test_a_swapped_drive_is_still_changed_not_serviced(self):
        before, after = scans_a_day_apart()
        after['disks'][1] = {'model': 'WD Blue SN570', 'media_type': 'SSD', 'size_gb': 500,
                             'serial_hash': 'cccc', 'power_on_hours': 2}
        result = compare(before, after)
        self.assertEqual(result['changed'], ['Storage drive'])
        self.assertEqual(result['serviced'], [])


class ServicedBatteryTests(SimpleTestCase):
    """A recelled battery keeps its case and serial, but its counters and capacity give it away."""

    def test_same_serial_with_cycles_reset_is_serviced_not_replaced(self):
        after = laptop()
        after['battery']['cycle_count'] = 1
        result = compare(laptop(), after)
        self.assertEqual(result['changed'], [])
        self.assertEqual(result['serviced'], ['Battery'])
        self.assertIn('cycle count went down', component(result, 'Battery')['items'][0]['detail'])

    def test_same_serial_with_cycles_reset_to_zero_is_serviced(self):
        # A reset count reads 0, which the scan saves as None ("not reported").
        after = laptop()
        after['battery']['cycle_count'] = None
        result = compare(laptop(), after)
        self.assertEqual(result['serviced'], ['Battery'])
        self.assertIn('had 412 charge cycles', component(result, 'Battery')['items'][0]['detail'])

    def test_no_cycle_count_in_either_scan_is_not_service(self):
        before, after = laptop(), laptop()
        before['battery']['cycle_count'] = after['battery']['cycle_count'] = None
        self.assertEqual(compare(before, after)['serviced'], [])

    def test_same_serial_with_much_more_capacity_is_serviced(self):
        before, after = laptop(), laptop()
        before['battery']['full_charge_capacity'] = 28000
        after['battery']['full_charge_capacity'] = 41000
        after['battery']['cycle_count'] = 413
        result = compare(before, after)
        self.assertEqual(result['serviced'], ['Battery'])
        self.assertIn('41000 mWh', component(result, 'Battery')['items'][0]['detail'])

    def test_a_small_rise_after_recalibration_is_not_service(self):
        before, after = laptop(), laptop()
        before['battery']['full_charge_capacity'] = 30000
        after['battery']['full_charge_capacity'] = 31500     # under 10% of 42000
        self.assertEqual(compare(before, after)['serviced'], [])

    def test_a_different_serial_is_still_a_different_battery(self):
        after = laptop()
        after['battery'] = dict(after['battery'], serial_hash='bat2', cycle_count=1)
        result = compare(laptop(), after)
        self.assertEqual(result['changed'], ['Battery'])
        self.assertEqual(result['serviced'], [])


class DescribeSnapshotTests(SimpleTestCase):
    def test_every_part_is_listed_in_the_same_order_as_the_comparison(self):
        parts = describe_snapshot(laptop())
        self.assertEqual(
            [p['component'] for p in parts],
            [c['component'] for c in compare(laptop(), laptop())['components']],
        )
        self.assertTrue(all(p['status'] == 'read' for p in parts))

    def test_parts_are_described_in_plain_words(self):
        parts = {p['component']: p for p in describe_snapshot(laptop())}
        self.assertEqual(len(parts['Memory (RAM)']['items']), 2)
        self.assertIn('8 GB', parts['Memory (RAM)']['items'][0]['label'])
        self.assertIn('412 charge cycles', parts['Battery']['items'][0]['detail'])
        self.assertIn('2026-01-15', parts['Windows install']['items'][0]['detail'])

    def test_a_part_that_could_not_be_read_is_not_checked(self):
        data = dict(laptop(), ram=None, battery=None)
        parts = {p['component']: p for p in describe_snapshot(data)}
        self.assertEqual(parts['Memory (RAM)']['status'], 'not_checked')
        self.assertEqual(parts['Battery']['status'], 'not_checked')
        self.assertEqual(parts['Memory (RAM)']['items'], [])

    def test_serial_fingerprints_are_never_included(self):
        self.assertNotIn('serial_hash', str(describe_snapshot(laptop())))
        self.assertNotIn('bat1', str(describe_snapshot(laptop())))
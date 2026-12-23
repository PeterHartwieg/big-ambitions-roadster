"""Judge the committed rig logs, and keep the log parser in step with the C# that writes the lines."""
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
RIG = REPO / 'docs/reviews/rig'
SCRIPTS = REPO / 'unity/Roadster/Scripts'
spec = importlib.util.spec_from_file_location('check_log', REPO / 'tools/check-log.py')
check_log = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_log)

STARTUP = ['Version 0.0.3 loading.',
           'Vehicle registered: roadster:vehicletype_roadster (price 250000).',
           'Active: VehicleContractSettings.SetListOfVehiclesForSale.']
LANDED = 'Barrel roll landed: peak 6.3 m, rolled 360 degrees, touchdown 2.6 m/s, 2 degrees off level, 2.62 s in the air.'
CONTACT = "Contact (hit) with the car's BodyCollider: Tree (layer Roads), impact 13.0 m/s at 25 mph, on the car at x 0, y 0, z 0 m."


def wheel(name, state='down', load=9000, compressed=35):
    return f'{name}_Controller {state} load {load} N compressed {compressed}% slip 0.00/0.01 on Road'


def corner(**changed):
    wheels = [wheel('FrontLeft', **changed), wheel('FrontRight'), wheel('RearLeft'), wheel('RearRight')]
    return f'Corner: 30 mph, steer 0.30, lateral 0.50 g, throttle 0.00, brakes 0.00; {"; ".join(wheels)}.'


COMPLETE = STARTUP + [
    'Plumes found: 4 rear, 2 down.',
    'Launch (motors): 0-60 mph in 1.29 s (target 1.60 s).',
    'Launch (nitrogen): 0-60 mph in 0.60 s (target 0.60 s).',
    'Barrel roll to the right at 31 mph.', LANDED,
    'Barrel roll to the left at 23 mph.', LANDED,
    corner()]


def judge(lines, version='0.0.3', only=()):
    return check_log.judge('\r\n'.join('[Mod:Roadster] ' + line for line in lines), version, only)


def rig(name, version='0.0.3'):
    return check_log.judge((RIG / name).read_bytes().decode(), version)


def statuses(report):
    return {name: check['status'] for name, check in report['checks'].items()}


class RigLogTests(unittest.TestCase):
    def test_standing_roll_of_0_0_2_fails(self):
        report = rig('2026-10-31-pr1-0.0.3/before-log.txt', '0.0.2')
        self.assertEqual(report['checks']['roll-right'], {'status': 'FAIL', 'detail': 'line 8: started at 0 mph'})

    def test_matched_timing_session(self):
        report = rig('2026-11-01-pr1-0.0.3-timing/native-excerpts.log')
        self.assertEqual(report['checks']['motors']['detail'], '5 run(s), median 1.29 s, 1.29 to 1.30')
        self.assertEqual(report['checks']['nitrogen']['detail'], '3 run(s), median 0.60 s, 0.60 to 0.63')
        self.assertEqual(statuses(report)['roll-left'], 'PASS')
        self.assertEqual(report['notes'], ['not judged, other versions: 0.0.2'])
        before = rig('2026-11-01-pr1-0.0.3-timing/native-excerpts.log', '0.0.2')
        self.assertEqual(before['checks']['motors']['detail'], '5 run(s), median 1.31 s, 1.30 to 1.31')

    def test_full_player_log(self):
        report = rig('2026-11-07-rdstr-0.0.3-native/logs/Player-windowed.log')
        self.assertEqual(report['checks']['lines']['status'], 'PASS')
        self.assertEqual(report['checks']['roll-left'], {'status': 'PASS', 'detail': '2 clean roll(s)'})
        self.assertEqual(report['checks']['corners'],
                         {'status': 'FAIL', 'detail': 'line 468: RearRight_Controller load 15210 N'})

    def test_rolls_that_hit_scenery_are_not_counted(self):
        spans = json.loads((RIG / '2026-10-31-pr1-0.0.3/roll-log-spans.json').read_text())
        lines = [line for span in spans for line in (span['start'], *span['contacts_during_roll'], span['landed'])]
        report = check_log.judge('\n'.join(['[Mod:Roadster] ' + line for line in STARTUP] + lines), '0.0.3')
        self.assertEqual(report['checks']['roll-right'], {'status': 'PASS', 'detail': '2 clean roll(s)'})
        self.assertEqual(report['checks']['roll-left'], {
            'status': 'NOT SEEN', 'detail': '0 clean roll(s); not counted, the car touched something: line 6, 11'})


class JudgeTests(unittest.TestCase):
    def test_complete_log_passes(self):
        self.assertEqual(set(statuses(judge(COMPLETE)).values()), {'PASS'})

    def test_missing_evidence_is_not_a_pass(self):
        report = judge(STARTUP)
        self.assertEqual(report['verdict'], 'NOT SEEN')
        self.assertEqual({name for name, status in statuses(report).items() if status == 'PASS'}, {'startup', 'lines'})

    def assert_only_failure(self, name, old, new):
        lines = [line.replace(old, new) for line in COMPLETE]
        self.assertNotEqual(lines, COMPLETE)
        found = statuses(judge(lines))
        self.assertEqual([check for check, status in found.items() if status == 'FAIL'], [name])

    def test_each_limit(self):
        for name, old, new in (
                ('startup', 'Active: ', 'Active: Other.'),
                ('plumes', '4 rear', '3 rear'),
                ('motors', '1.29 s', '1.36 s'),
                ('motors', '1.29 s', '1.24 s'),
                ('nitrogen', '0.60 s (', '0.64 s ('),
                ('roll-right', 'right at 31', 'right at 3'),
                ('corners', 'load 9000', 'load 14000'),
                ('corners', 'compressed 35', 'compressed 70'),
                ('corners', 'FrontLeft_Controller down', 'FrontLeft_Controller UP')):
            with self.subTest(name=name, new=new):
                self.assert_only_failure(name, old, new)

    def test_each_landing_limit(self):
        for old, new in (('peak 6.3', 'peak 5.7'), ('peak 6.3', 'peak 6.9'), ('rolled 360', 'rolled 340'),
                         ('touchdown 2.6', 'touchdown 5.1'), ('2 degrees', '10 degrees'), ('2.62 s', '2.90 s')):
            with self.subTest(new=new):
                lines = STARTUP + ['Barrel roll to the left at 23 mph.', LANDED.replace(old, new)]
                self.assertEqual(statuses(judge(lines))['roll-left'], 'FAIL')

    def test_roll_without_landing_or_start_fails(self):
        self.assertEqual(statuses(judge(STARTUP + ['Barrel roll to the left at 23 mph.']))['roll-left'], 'FAIL')
        self.assertEqual(statuses(judge(STARTUP + [LANDED]))['lines'], 'FAIL')

    def test_contact_does_not_excuse_a_standing_start(self):
        lines = STARTUP + ['Barrel roll to the left at 0 mph.', CONTACT, LANDED]
        self.assertEqual(statuses(judge(lines))['roll-left'], 'FAIL')

    def test_corner_lines_during_a_roll_are_not_judged(self):
        roll = ['Barrel roll to the left at 23 mph.', corner(state='UP', load=0), LANDED]
        report = judge(STARTUP + roll)
        self.assertEqual(statuses(report)['roll-left'], 'PASS')
        self.assertEqual(report['checks']['corners'],
                         {'status': 'NOT SEEN', 'detail': 'no corner line; not counted, logged during a roll: 1'})
        self.assertEqual(statuses(judge(STARTUP + roll + [corner()]))['corners'], 'PASS')
        self.assertEqual(judge(STARTUP + roll + [corner(state='UP')])['checks']['corners'],
                         {'status': 'FAIL', 'detail': 'line 7: FrontLeft_Controller UP'})

    def test_roll_without_landing_hides_no_corner_lines(self):
        start = 'Barrel roll to the left at 23 mph.'
        for lines in ([start, CONTACT, corner(state='UP')], [start, CONTACT, corner(state='UP'), start, LANDED]):
            with self.subTest(lines=lines):
                self.assertEqual(statuses(judge(STARTUP + lines))['corners'], 'FAIL')

    def test_unknown_error_and_damaged_lines_fail(self):
        for line in ('ERROR Launch mode notice: boom', 'Not active: VehicleContractSettings.X (method not found).',
                     'Launch (motors): 0-60 mph in NaN s (target 1.60 s).', corner().replace('Front', 'Front;', 1)[:90]):
            with self.subTest(line=line):
                self.assertEqual(statuses(judge(COMPLETE + [line]))['lines'], 'FAIL')

    def test_decimal_commas(self):
        lines = [re.sub(r'(?<=[a-z(/] |.[/-])(\d)\.(\d)', r'\1,\2', line) if 'Version' not in line else line for line in COMPLETE]
        self.assertIn('1,29 s', ' '.join(lines))
        self.assertEqual(judge(lines)['verdict'], 'PASS')

    def test_wrong_version_fails(self):
        report = judge(COMPLETE, '0.0.4')
        self.assertEqual(report['checks']['startup'], {'status': 'FAIL', 'detail': 'no load of version 0.0.4 (found: 0.0.3)'})

    def test_every_load_needs_its_startup_lines(self):
        self.assertEqual(statuses(judge(COMPLETE + STARTUP[:1]))['startup'], 'FAIL')

    def test_launch_that_hits_the_time_limit_is_noted(self):
        ended = 'Launch ended at 58 mph after 1.52 s (throttle 0.85, steering 0.00, wheels down 4).'
        released = 'Launch ended at 12 mph after 0.34 s (throttle 0.00, steering 0.00, wheels down 4).'
        self.assertEqual(judge(STARTUP + [ended, released])['notes'],
                         ['1 launch(es) hit the 1.5 s limit below 60 mph with the throttle held: line 4'])


class CommandTests(unittest.TestCase):
    def run_tool(self, lines, *args):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'Player.log'
            path.write_bytes('\n'.join('[Mod:Roadster] ' + line for line in lines).encode())
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = check_log.main([str(path), '--version', '0.0.3', *args])
            return code, out.getvalue(), hashlib.sha256(path.read_bytes()).hexdigest()

    def test_exit_codes(self):
        self.assertEqual(self.run_tool(COMPLETE)[0], 0)
        self.assertEqual(self.run_tool(COMPLETE + ['ERROR'])[0], 1)
        self.assertEqual(self.run_tool(STARTUP)[0], 3)

    def test_only_keeps_startup_and_error_checks(self):
        code, out, _ = self.run_tool(COMPLETE[:5], '--only', 'motors', '--json')
        self.assertEqual((code, list(json.loads(out)['checks'])), (0, ['startup', 'lines', 'motors']))
        self.assertEqual(self.run_tool(COMPLETE[:5] + ['ERROR'], '--only', 'motors')[0], 1)

    def test_json_identifies_the_log(self):
        _, out, digest = self.run_tool(COMPLETE, '--json')
        self.assertEqual(json.loads(out)['log_sha256'], digest)

    def test_missing_file_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            check_log.main(['no-such-file.log'])
        self.assertEqual(raised.exception.code, 2)


def read_template(source, start):
    text, i = '', start
    while source[i] != '"':
        if source[i] == '{':
            depth, end, quoted = 1, i + 1, False
            while depth:
                quoted ^= source[end] == '"'
                depth += 0 if quoted else {'{': 1, '}': -1}.get(source[end], 0)
                end += 1
            text += sample(source[i + 1:end - 1])
            i = end
        else:
            text += source[i]
            i += 1
    return text, i + 1


def sample(hole):
    decimals = re.search(r':F(\d)$', hole)
    if decimals:
        return f'{12:.{decimals.group(1)}f}'
    choice = re.search(r'\? "([^"]+)"', hole)
    if choice:
        return choice.group(1)
    if hole == 'wheels':
        return '; '.join([joined_templates('$"{w.name.Replace(')] * 4)
    return {'TypeName': 'roadster:vehicletype_roadster', 'kind': 'hit'}.get(hole, '4')


def joined_templates(opening):
    source = next(text for path in SCRIPTS.glob('*.cs') if opening in (text := path.read_text(encoding='utf-8-sig')))
    return read_concatenation(source, source.index(opening))


def read_concatenation(source, i):
    text = ''
    while match := re.compile(r'\s*\+?\s*\$?"').match(source, i):
        part, i = read_template(source, match.end())
        text += part
    return text


def info_lines():
    for path in sorted(SCRIPTS.glob('*.cs')):
        source = path.read_text(encoding='utf-8-sig')
        for match in re.finditer(r'Log\.Info\(', source):
            yield read_concatenation(source, match.end())


class SourceContractTests(unittest.TestCase):
    def test_every_info_line_in_the_mod_is_known(self):
        kinds = {}
        for line in info_lines():
            kind = check_log.classify(line)[0]
            self.assertNotEqual(kind, 'unexpected', line)
            kinds[kind] = line
        self.assertEqual(set(kinds), set(check_log.EVENTS))

    def test_limits_match_the_mod_and_checks(self):
        drive = (SCRIPTS / 'RoadsterDrive.cs').read_text(encoding='utf-8-sig')
        self.assertIn(f'LaunchMaxSeconds = {check_log.LAUNCH_LIMIT}f', drive)
        checks = (REPO / 'CHECKS.md').read_text(encoding='utf-8')
        motors, nitrogen = check_log.LAUNCH_SECONDS['motors'], check_log.LAUNCH_SECONDS['nitrogen']
        for text in (f'within {motors[0]} to {motors[1]}', f'within {nitrogen[0]} to {nitrogen[1]}',
                     f'peak {check_log.ROLL_PEAK[0]} to {check_log.ROLL_PEAK[1]} m', f'rolled {check_log.ROLL_DEGREES}',
                     f'at most {check_log.MAX_TOUCHDOWN} m/s', f'under {check_log.TILT_LIMIT} degrees',
                     f'{check_log.ROLL_AIR_SECONDS[0]} to {check_log.ROLL_AIR_SECONDS[1]} s in the air',
                     f'under {check_log.LOAD_LIMIT:,} N', f'under {check_log.COMPRESSION_LIMIT}%',
                     f'{check_log.PLUMES[0]} rear, {check_log.PLUMES[1]} down'):
            with self.subTest(text=text):
                self.assertTrue(text in checks, f'{text!r} is not in CHECKS.md')


if __name__ == '__main__':
    unittest.main()
